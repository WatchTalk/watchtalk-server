"""Phase 8 Eluvix integration: Brain (:3590) identity/turns, Router (:3588) STT/TTS.

The Watch holds only its revocable ``elx_brain_*`` voice token. This module
verifies that token against the Brain, proxies pairing/complications/
approvals, and provides the three Pipecat pipeline services for the
``eluvix`` profile. In that profile there are no direct Ollama or cloud
calls from this server: inference, STT and TTS all go through the Router,
agent turns through the Brain.

TLS verification is never disabled. ``ELUVIX_CA_CERT`` (a private CA bundle,
e.g. ``brain-cert.pem``) is honoured when configured; a configured but
missing bundle fails closed instead of silently falling back.
"""

import asyncio
import hashlib
import io
import json
import os
import ssl
import time
import wave
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from loguru import logger
from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    TranscriptionFrame,
    TTSAudioRawFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.settings import STTSettings, TTSSettings
from pipecat.services.stt_service import SegmentedSTTService
from pipecat.services.tts_service import TTSService
from pipecat.transcriptions.language import Language
from pipecat.utils.time import time_now_iso8601
from pipecat.utils.tracing.service_decorators import traced_llm

from watchtalk_server import protocol
from watchtalk_server.frames import AgentEventFrame
from watchtalk_server.pipelines import UNHEARD_PROMPT
from watchtalk_server.tracing import NO_TRACES, TurnTraces

# Mirrors agent.NO_ANSWER_LINE / agent.UNHEARD_LINE; kept local so importing
# the STT/TTS services (voice samples) does not pull in the LangChain agent.
NO_ANSWER_LINE = "Sorry, I couldn't finish that."
UNHEARD_LINE = "Sorry, I didn't catch that."
PASSKEY_LINE = " Queued on your phone for a Passkey tap."

TOKEN_CACHE_TTL_SECONDS = 30.0
TOKEN_CACHE_MAX = 512
DEFAULT_ROUTER_URL = "https://127.0.0.1:3588"


def _verify(ca_cert: str | Path | None) -> ssl.SSLContext | bool:
    """TLS verification for Brain/Router calls: the configured CA, else system roots."""
    if ca_cert:
        path = Path(ca_cert)
        if not path.is_file():
            raise FileNotFoundError(f"ELUVIX_CA_CERT does not exist: {path}")
        return ssl.create_default_context(cafile=str(path))
    return True


def _client(
    ca_cert: str | Path | None,
    transport: httpx.AsyncBaseTransport | None,
    timeout: httpx.Timeout,
) -> httpx.AsyncClient:
    # trust_env=False: Brain/Router are local or tailnet services; ambient
    # proxy environment must never carry bearer tokens or break local calls.
    return httpx.AsyncClient(
        verify=_verify(ca_cert), transport=transport, timeout=timeout, trust_env=False
    )


def _json_body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


# MARK: - Principal and session context


@dataclass(frozen=True)
class EluvixPrincipal:
    """A tenant verified by the Brain from an ``elx_brain_*`` voice token."""

    tenant_id: str
    principal_id: str = ""
    display_name: str = ""
    role_preset: str = ""
    enabled_scopes: tuple[str, ...] = ()
    assigned_connectors: tuple[str, ...] = ()
    daily_cloud_quota_usd: float = 0.0
    # Only present when the gateway secret matched (Brain decides); used for
    # Router STT/TTS so the Watch itself never holds a Router key.
    router_api_key: str | None = None

    @property
    def owner_key(self) -> str:
        """Stable per-tenant owner id for push registrations and isolation."""
        return f"eluvix:{self.tenant_id}"


@dataclass
class EluvixSessionContext:
    bearer_token: str
    principal: EluvixPrincipal
    tier: str | None = None
    send_control: Callable[[dict[str, Any]], Awaitable[None]] | None = None


# MARK: - Brain client


class EluvixClient:
    """Brain (:3590) HTTP client with a bounded, short-lived token cache.

    ``transport`` is injectable so tests run entirely in-process with
    ``httpx.MockTransport`` and no real sockets.
    """

    def __init__(
        self,
        brain_url: str | None = None,
        router_url: str | None = None,
        router_api_key: str | None = None,
        ca_cert: str | Path | None = None,
        gateway_secret: str | None = None,
        tailnet_ws_url: str | None = None,
        tunnel_ws_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.brain_url = brain_url.rstrip("/") if brain_url else None
        self.router_url = (router_url or DEFAULT_ROUTER_URL).rstrip("/")
        self.router_api_key = router_api_key or None
        self.ca_cert = Path(ca_cert) if ca_cert else None
        self.gateway_secret = gateway_secret or None
        self.tailnet_ws_url = tailnet_ws_url
        self.tunnel_ws_url = tunnel_ws_url
        self.transport = transport
        self._clock = clock
        self._cache: OrderedDict[str, tuple[float, EluvixPrincipal]] = OrderedDict()
        if self.ca_cert is not None:
            _verify(self.ca_cert)  # fail closed at startup on a missing bundle

    def http_client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        return _client(self.ca_cert, self.transport, timeout)

    async def verify_watch_token(self, raw_token: str) -> EluvixPrincipal | None:
        """The tenant for an ``elx_brain_*`` voice token, or None.

        Cached by SHA-256 of the token for 30 s (bounded), so a revoked
        token stops working within that window and the raw token is never
        kept as a cache key.
        """
        if not self.brain_url or not raw_token.startswith("elx_brain_"):
            return None
        key = hashlib.sha256(raw_token.encode()).hexdigest()
        now = self._clock()
        cached = self._cache.get(key)
        if cached is not None:
            if cached[0] > now:
                self._cache.move_to_end(key)
                return cached[1]
            del self._cache[key]
        headers = {"Authorization": f"Bearer {raw_token}"}
        if self.gateway_secret:
            headers["x-eluvix-gateway-secret"] = self.gateway_secret
        try:
            async with self.http_client(httpx.Timeout(5.0)) as client:
                response = await client.get(
                    f"{self.brain_url}/api/v1/watch/session", headers=headers
                )
        except httpx.HTTPError as e:
            logger.warning(f"Eluvix Brain token check failed ({type(e).__name__})")
            return None
        if response.status_code != 200:
            self._cache.pop(key, None)
            return None
        body = _json_body(response)
        tenant_id = body.get("tenantId")
        channel = body.get("channel")
        if not isinstance(tenant_id, str) or not tenant_id:
            return None
        if channel is not None and channel != "voice":
            return None
        principal = EluvixPrincipal(
            tenant_id=tenant_id,
            principal_id=str(body.get("principalId") or ""),
            display_name=str(body.get("displayName") or ""),
            role_preset=str(body.get("rolePreset") or ""),
            enabled_scopes=tuple(str(s) for s in body.get("enabledScopes") or ()),
            assigned_connectors=tuple(str(s) for s in body.get("assignedConnectors") or ()),
            daily_cloud_quota_usd=float(body.get("dailyCloudQuotaUsd") or 0.0),
            router_api_key=body.get("routerApiKey") or None,
        )
        self._cache[key] = (now + TOKEN_CACHE_TTL_SECONDS, principal)
        self._cache.move_to_end(key)
        while len(self._cache) > TOKEN_CACHE_MAX:
            self._cache.popitem(last=False)
        return principal

    async def redeem_pair(
        self,
        payload: dict[str, Any],
        client_ip: str | None,
        public_ws_fallback: str | None = None,
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        """Proxy a 6-character pairing redemption to the Brain.

        Only the pairing fields are forwarded. On success the gateway URLs
        this server is reachable at win over whatever the Brain guessed.
        """
        assert self.brain_url
        forwarded = {
            k: payload[k]
            for k in ("code", "platform", "device_model", "deviceModel")
            if k in payload
        }
        headers: dict[str, str] = {}
        if client_ip:
            headers["x-forwarded-for"] = client_ip
        if public_ws_fallback:
            headers["x-watchtalk-public-ws-url"] = public_ws_fallback
        try:
            async with self.http_client(httpx.Timeout(10.0)) as client:
                response = await client.post(
                    f"{self.brain_url}/api/v1/auth/pair/redeem",
                    json=forwarded,
                    headers=headers,
                )
        except httpx.HTTPError as e:
            logger.warning(f"Eluvix Brain pairing failed ({type(e).__name__})")
            return 502, {"error": {"code": "brain_unavailable", "message": "Pairing is unavailable."}}, {}
        body = _json_body(response)
        if response.status_code == 200:
            if self.tailnet_ws_url:
                body["tailnet_url"] = self.tailnet_ws_url
            if self.tunnel_ws_url:
                body["tunnel_url"] = self.tunnel_ws_url
            if not body.get("tailnet_url") and not body.get("tunnel_url") and public_ws_fallback:
                body["tailnet_url"] = public_ws_fallback
        out_headers = {}
        if retry_after := response.headers.get("retry-after"):
            out_headers["Retry-After"] = retry_after
        return response.status_code, body, out_headers

    async def fetch_complications(self, raw_token: str) -> tuple[int, dict[str, Any]]:
        assert self.brain_url
        try:
            async with self.http_client(httpx.Timeout(5.0)) as client:
                response = await client.get(
                    f"{self.brain_url}/api/v1/watch/complications",
                    headers={"Authorization": f"Bearer {raw_token}"},
                )
        except httpx.HTTPError as e:
            logger.warning(f"Eluvix Brain complications failed ({type(e).__name__})")
            return 502, {"error": "brain_unavailable"}
        return response.status_code, _json_body(response)

    async def decide_approval(
        self, raw_token: str, approval_id: str, decision: str
    ) -> tuple[int, dict[str, Any]]:
        assert self.brain_url
        try:
            async with self.http_client(httpx.Timeout(10.0)) as client:
                response = await client.post(
                    f"{self.brain_url}/api/v1/approvals/{quote(approval_id, safe='')}/decide",
                    json={"decision": decision},
                    headers={"Authorization": f"Bearer {raw_token}"},
                )
        except httpx.HTTPError as e:
            logger.warning(f"Eluvix Brain approval decide failed ({type(e).__name__})")
            return 502, {"error": "brain_unavailable"}
        return response.status_code, _json_body(response)


def complications_frame(data: dict[str, Any]) -> dict[str, Any]:
    """A Brain complications payload as a Wire v1 ``complications.update``."""
    return protocol.complications_update(
        cluster_shield=str(data.get("clusterShield") or "green"),
        pending_approvals=int(data.get("pendingApprovals") or 0),
        next_commitment=str(data.get("nextCommitment") or "All clear"),
        short_text=str(data.get("shortText") or "OK"),
        updated_at=str(data.get("updatedAt") or ""),
    )


# MARK: - Router STT / TTS shared bits


def _router_headers(api_key: str | None, tenant_id: str | None) -> dict[str, str]:
    headers = {"x-eluvix-model-ceiling": "local-only", "x-eluvix-hops": "1"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if tenant_id:
        headers["X-Eluvix-Tenant"] = tenant_id
    return headers


def _resolve_router(
    base_url: str | None, api_key: str | None, ca_cert: str | Path | None
) -> tuple[str, str | None, Path | None]:
    url = (base_url or os.environ.get("ELUVIX_ROUTER_URL") or DEFAULT_ROUTER_URL).rstrip("/")
    key = api_key or os.environ.get("ELUVIX_ROUTER_API_KEY") or None
    cert = ca_cert or os.environ.get("ELUVIX_CA_CERT") or None
    return url, key, Path(cert) if cert else None


@dataclass
class EluvixSTTSettings(STTSettings):
    model: str = "whisper-1"  # type: ignore[assignment]
    language: Any = "en"


class EluvixRouterSTTService(SegmentedSTTService):
    """VAD-segmented 16 kHz audio to Router ``/api/v1/audio/transcriptions``."""

    Settings = EluvixSTTSettings

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        tenant_id: str | None = None,
        ca_cert: str | Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        settings: EluvixSTTSettings | None = None,
        **kwargs,
    ):
        merged = self.Settings()
        if settings is not None:
            merged.apply_update(settings)
        super().__init__(sample_rate=protocol.UPLINK_SAMPLE_RATE, settings=merged, **kwargs)
        self._router_url, self._api_key, self._ca_cert = _resolve_router(base_url, api_key, ca_cert)
        self._tenant_id = tenant_id
        self._transport = transport

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        if not audio:
            return
        wav_bytes = audio if audio[:4] == b"RIFF" else _wav(audio, protocol.UPLINK_SAMPLE_RATE)
        model = getattr(self._settings, "model", None) or "whisper-1"
        language = getattr(self._settings, "language", None) or "en"
        language_code = getattr(language, "value", language)
        try:
            await self.start_processing_metrics()
            async with _client(self._ca_cert, self._transport, httpx.Timeout(60.0)) as client:
                response = await client.post(
                    f"{self._router_url}/api/v1/audio/transcriptions",
                    files={"file": ("segment.wav", wav_bytes, "audio/wav")},
                    data={"model": str(model), "language": str(language_code), "response_format": "json"},
                    headers=_router_headers(self._api_key, self._tenant_id),
                )
            await self.stop_processing_metrics()
            if response.status_code != 200:
                yield ErrorFrame(error=f"Eluvix Router STT failed ({response.status_code})")
                return
            text = str(_json_body(response).get("text") or "").strip()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a failed segment becomes an error frame
            yield ErrorFrame(error=f"Eluvix Router STT failed ({type(e).__name__})")
            return
        if not text:
            await self.push_frame(AgentEventFrame("stt_empty:blank:0.00"))
            return
        yield TranscriptionFrame(text, self._user_id, time_now_iso8601(), Language.EN)


@dataclass
class EluvixTTSSettings(TTSSettings):
    model: str = "kokoro"  # type: ignore[assignment]
    voice: Any = "af_heart"
    language: Any = "en"


class EluvixRouterTTSService(TTSService):
    """Clause text to Router ``/api/v1/audio/speech``; 24 kHz mono PCM out.

    ``push_start_frame``/``push_stop_frames`` are on, as in Pipecat's Kokoro
    service, so the base class emits ``TTSStartedFrame``/``TTSStoppedFrame``
    and ``run_tts`` yields only audio.
    """

    Settings = EluvixTTSSettings

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        tenant_id: str | None = None,
        ca_cert: str | Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        settings: EluvixTTSSettings | None = None,
        **kwargs,
    ):
        merged = self.Settings()
        if settings is not None:
            merged.apply_update(settings)
        kwargs.setdefault("sample_rate", protocol.DOWNLINK_SAMPLE_RATE)
        super().__init__(
            push_start_frame=True, push_stop_frames=True, settings=merged, **kwargs
        )
        self._router_url, self._api_key, self._ca_cert = _resolve_router(base_url, api_key, ca_cert)
        self._tenant_id = tenant_id
        self._transport = transport
        self._voice_id = str(getattr(merged, "voice", None) or "af_heart")

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        # Read the voice on every call so an in-call voice.set (which updates
        # settings.voice) and standalone sample synthesis both take effect.
        voice = str(getattr(self._settings, "voice", None) or self._voice_id)
        model = str(getattr(self._settings, "model", None) or "kokoro")
        try:
            await self.start_tts_usage_metrics(text)
            async with _client(self._ca_cert, self._transport, httpx.Timeout(60.0)) as client:
                response = await client.post(
                    f"{self._router_url}/api/v1/audio/speech",
                    json={"model": model, "voice": voice, "input": text, "response_format": "wav"},
                    headers=_router_headers(self._api_key, self._tenant_id),
                )
            if response.status_code != 200:
                yield ErrorFrame(error=f"Eluvix Router TTS failed ({response.status_code})")
                return
            pcm = _pcm24k(response.content)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a failed synthesis becomes an error frame
            yield ErrorFrame(error=f"Eluvix Router TTS failed ({type(e).__name__})")
            return
        finally:
            await self.stop_ttfb_metrics()
        chunk = protocol.DOWNLINK_SAMPLE_RATE * 2 // 25  # 40 ms
        for start in range(0, len(pcm), chunk):
            await self.stop_ttfb_metrics()
            yield TTSAudioRawFrame(
                audio=pcm[start : start + chunk],
                sample_rate=protocol.DOWNLINK_SAMPLE_RATE,
                num_channels=1,
                context_id=context_id,
            )


def _wav(pcm: bytes, sample_rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return out.getvalue()


def _pcm24k(raw: bytes) -> bytes:
    """Router speech bytes as 24 kHz mono PCM16 (WAV decoded, stereo folded, resampled)."""
    if raw[:4] != b"RIFF":
        return raw  # raw PCM16LE at the downlink rate
    with wave.open(io.BytesIO(raw), "rb") as w:
        channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        frames = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"unsupported Router TTS sample width {width}")
    if channels > 1:
        import numpy as np

        samples = np.frombuffer(frames, dtype=np.int16).reshape(-1, channels)
        frames = samples.mean(axis=1).astype(np.int16).tobytes()
    if rate != protocol.DOWNLINK_SAMPLE_RATE:
        import numpy as np
        import soxr

        resampled = soxr.resample(
            np.frombuffer(frames, dtype=np.int16), rate, protocol.DOWNLINK_SAMPLE_RATE
        )
        frames = np.asarray(resampled).astype(np.int16).tobytes()
    return frames


# MARK: - Brain LLM service


def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in (None, "text")
        ]
        return " ".join(p for p in parts if p).strip()
    return ""


class EluvixBrainLLMService(OpenAILLMService):
    """Streams a Brain ``/api/v1/chat`` SSE turn as LLM text.

    Subclasses Pipecat's OpenAI service only for frame handling, like
    ``AgentLLMService``; it never calls OpenAI or Ollama. Barge-in cancels
    the turn task, which exits the httpx stream context and aborts the
    Brain request immediately.
    """

    def __init__(
        self,
        *,
        eluvix_client: EluvixClient,
        session_ctx: EluvixSessionContext,
        traces: TurnTraces = NO_TRACES,
        call_log: Any = None,
        **kwargs,
    ):
        super().__init__(
            api_key="unused", settings=OpenAILLMService.Settings(model="eluvix-brain"), **kwargs
        )
        self._eluvix = eluvix_client
        self._session = session_ctx
        self._traces = traces
        # Accepted for pipeline symmetry; tenant turns are not written to the
        # single-user chat thread (Brain keeps tenant memory).
        self._call_log = call_log
        self._background: set[asyncio.Task] = set()

    @traced_llm
    async def _process_context(self, context: LLMContext):
        messages = [m for m in context.get_messages() if isinstance(m, dict)]
        if messages and _message_text(messages[-1]) == UNHEARD_PROMPT:
            await self.push_frame(AgentEventFrame("unheard_turn"))
            await self._push_llm_text(UNHEARD_LINE)
            return
        user_text = ""
        for message in reversed(messages):
            if message.get("role") == "user" and (text := _message_text(message)):
                user_text = text
                break
        if not user_text:
            for message in reversed(messages):
                if message.get("role") in ("developer", "system") and (text := _message_text(message)):
                    user_text = text
                    break
        if not user_text or not self._eluvix.brain_url:
            return
        await self.start_ttfb_metrics()
        spoke = False
        spoken: list[str] = []
        saw_tool_or_approval = False
        queued_tap_only = False
        payload: dict[str, Any] = {"message": user_text, "scope": "auto", "voiceMode": True}
        if self._session.tier:
            payload["tier"] = self._session.tier
        headers = {
            "Authorization": f"Bearer {self._session.bearer_token}",
            "Accept": "text/event-stream",
        }
        timeout = httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0)
        try:
            async with self._eluvix.http_client(timeout) as client:
                async with client.stream(
                    "POST", f"{self._eluvix.brain_url}/api/v1/chat", json=payload, headers=headers
                ) as response:
                    if response.status_code != 200:
                        await response.aread()
                        raise RuntimeError(f"brain chat {response.status_code}")
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw or raw == "[DONE]":
                            continue
                        try:
                            event = json.loads(raw)
                        except ValueError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        kind = event.get("type")
                        if kind == "route":
                            if self._session.send_control is not None:
                                await self._session.send_control(
                                    protocol.agent_route(
                                        upstream=str(event.get("upstream") or "eluvix-router"),
                                        model=str(event.get("model") or ""),
                                        tier=str(event.get("tier") or "auto"),
                                        local=bool(event.get("local", True)),
                                        cost_usd=float(event.get("costUsd") or 0.0),
                                    )
                                )
                        elif kind == "token":
                            text = str(event.get("text") or "")
                            if not text:
                                continue
                            if not spoke:
                                await self.stop_ttfb_metrics()
                                await self.push_frame(AgentEventFrame("agent_first_text"))
                                spoke = True
                            spoken.append(text)
                            await self._push_llm_text(text)
                        elif kind == "tool_call":
                            saw_tool_or_approval = True
                            name = str(event.get("name") or "tool")[:64]
                            await self.push_frame(AgentEventFrame(f"eluvix_tool:{name}"))
                        elif kind == "approval_card":
                            saw_tool_or_approval = True
                            approval = event.get("approval") or {}
                            voice_ok = bool(event.get("voiceApprovable", False))
                            queued_tap_only = queued_tap_only or not voice_ok
                            if self._session.send_control is not None:
                                await self._session.send_control(
                                    protocol.approval_staged(
                                        approval_id=str(approval.get("id") or ""),
                                        kind=str(approval.get("kind") or ""),
                                        title=str(approval.get("title") or ""),
                                        voice_approvable=voice_ok,
                                        expires_at=approval.get("expiresAt"),
                                    )
                                )
                        elif kind == "stop_and_ask" and not spoke:
                            text = str((event.get("stopAndAsk") or {}).get("message") or "")
                            if text:
                                await self.stop_ttfb_metrics()
                                await self.push_frame(AgentEventFrame("agent_first_text"))
                                spoke = True
                                spoken.append(text)
                                await self._push_llm_text(text)
        except asyncio.CancelledError:
            # Barge-in: the stream context has exited, aborting the Brain
            # request; nothing more is spoken for this turn.
            raise
        except Exception as e:  # noqa: BLE001 - a failed turn is spoken as such
            logger.warning(f"Eluvix Brain turn failed ({type(e).__name__})")
            await self.push_frame(AgentEventFrame(f"agent_error:{type(e).__name__}"))
        if queued_tap_only and "passkey" not in "".join(spoken).lower():
            spoke = True
            await self._push_llm_text(PASSKEY_LINE)
        if not spoke:
            await self.stop_ttfb_metrics()
            await self._push_llm_text(NO_ANSWER_LINE)
        if saw_tool_or_approval and self._session.send_control is not None:
            task = asyncio.create_task(self._refresh_complications())
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def _refresh_complications(self):
        try:
            status, data = await self._eluvix.fetch_complications(self._session.bearer_token)
            if status == 200 and self._session.send_control is not None:
                await self._session.send_control(complications_frame(data))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - best-effort refresh
            logger.warning(f"Eluvix complications refresh failed ({type(e).__name__})")
