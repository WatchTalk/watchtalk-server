"""Phase 8 Eluvix integration: Brain/Router over httpx.MockTransport, no real sockets
to Brain/Router (the /ws test uses a loopback uvicorn like test_push)."""

import asyncio
import io
import json
import threading
import time
import wave

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from websockets.asyncio.client import connect

from watchtalk_server import protocol
from watchtalk_server.app import create_app
from watchtalk_server.config import ConfigError, load_profile, load_settings
from watchtalk_server.eluvix import (
    EluvixBrainLLMService,
    EluvixClient,
    EluvixPrincipal,
    EluvixRouterSTTService,
    EluvixRouterTTSService,
    EluvixSessionContext,
)
from watchtalk_server.testclient import read_uplink_wav

from .conftest import FIXTURES, free_port, start_message

JOSH = "elx_brain_josh_watch-a1b2_secret"
MOM = "elx_brain_mom_watch-c3d4_secret"
STATIC = "s" * 44
TENANTS = {JOSH: "josh", MOM: "mom"}


def wav_bytes(rate=24000, seconds=0.1, channels=1):
    frames = int(rate * seconds)
    pcm = b"".join((1000).to_bytes(2, "little", signed=True) for _ in range(frames * channels))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


class MockEluvix:
    """Brain :3590 + Router :3588 in one MockTransport handler."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.pair_calls = 0
        self.session_calls = 0
        self.decisions: list[tuple[str, str, str]] = []
        self.chat_payloads: list[dict] = []
        self.speech_rate = 24000
        self.revoked: set[str] = set()

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        auth = request.headers.get("authorization", "").removeprefix("Bearer ")
        if path == "/api/v1/watch/session":
            self.session_calls += 1
            tenant = TENANTS.get(auth)
            if tenant is None or auth in self.revoked:
                return httpx.Response(401, json={"error": "invalid"})
            body = {
                "tenantId": tenant,
                "principalId": f"principal:{tenant}",
                "displayName": tenant.title(),
                "rolePreset": "operator-admin" if tenant == "josh" else "personal-family",
                "channel": "voice",
                "enabledScopes": ["cluster", "personal"],
                "assignedConnectors": ["cluster-telemetry"],
                "dailyCloudQuotaUsd": 15 if tenant == "josh" else 1.5,
            }
            if request.headers.get("x-eluvix-gateway-secret") == "gw-secret":
                body["routerApiKey"] = f"router-key-{tenant}"
            return httpx.Response(200, json=body)
        if path == "/api/v1/auth/pair/redeem":
            self.pair_calls += 1
            payload = json.loads(request.content)
            if payload.get("code") != "GOOD12":
                return httpx.Response(401, json={"error": {"code": "invalid_code"}})
            return httpx.Response(
                200,
                json={
                    "user_id": "josh",
                    "display_name": "Josh",
                    "device_id": "watch-a1b2",
                    "token": JOSH,
                    "tailnet_url": None,
                    "tunnel_url": None,
                    "access_client_id": None,
                    "access_client_secret": None,
                },
            )
        if path == "/api/v1/watch/complications":
            tenant = TENANTS.get(auth)
            if tenant is None:
                return httpx.Response(401, json={"error": "invalid"})
            pending = 2 if tenant == "josh" else 0
            return httpx.Response(
                200,
                json={
                    "tenantId": tenant,
                    "clusterShield": "amber" if pending else "green",
                    "pendingApprovals": pending,
                    "nextCommitment": f"{tenant} next",
                    "shortText": "2 tap" if pending else "OK",
                    "updatedAt": "2026-12-27T00:00:00Z",
                },
            )
        if path.startswith("/api/v1/approvals/") and path.endswith("/decide"):
            approval_id = path.split("/")[4]
            decision = json.loads(request.content)["decision"]
            self.decisions.append((auth, approval_id, decision))
            if approval_id == "never1":
                return httpx.Response(403, json={"error": {"code": "passkey_required"}})
            return httpx.Response(200, json={"status": decision})
        if path == "/api/v1/chat":
            self.chat_payloads.append(json.loads(request.content))
            events = [
                {"type": "route", "upstream": "local-router", "model": "eluvix/fast-local",
                 "tier": "eluvix/fast-local", "local": True, "costUsd": 0},
                {"type": "token", "text": "Pods are "},
                {"type": "token", "text": "healthy."},
                {"type": "approval_card",
                 "approval": {"id": "appr1", "kind": "delegate-work", "title": "Delegate it?",
                              "expiresAt": "2026-12-27T01:00:00Z"},
                 "voiceApprovable": True},
                {"type": "done", "rounds": 1, "text": "Pods are healthy."},
            ]
            body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
        if path == "/api/v1/audio/transcriptions":
            assert b"RIFF" in request.content
            return httpx.Response(200, json={"text": "How are my pods?"})
        if path == "/api/v1/audio/speech":
            return httpx.Response(200, content=wav_bytes(rate=self.speech_rate))
        return httpx.Response(404, json={"error": "not_found", "path": path})


def make_client(mock: MockEluvix, **kw) -> EluvixClient:
    return EluvixClient(
        brain_url="https://brain.test",
        router_url="https://router.test",
        gateway_secret="gw-secret",
        tailnet_ws_url="wss://tailnet.example/ws",
        tunnel_ws_url="wss://tunnel.example/ws",
        transport=mock.transport(),
        **kw,
    )


def make_app(tmp_path, mock: MockEluvix, **env_changes):
    env = {
        "WATCHTALK_PROFILE": "eluvix",
        "ELUVIX_BRAIN_URL": "https://brain.test",
        "ELUVIX_ROUTER_URL": "https://router.test",
        "WATCHTALK_TAILNET_URL": "wss://tailnet.example/ws",
        "WATCHTALK_TUNNEL_URL": "wss://tunnel.example/ws",
        "WATCHTALK_PUSH_STORE": str(tmp_path / "push.json"),
        "WATCHTALK_VOICEMAIL_STORE": str(tmp_path / "voicemail"),
        "WATCHTALK_CHAT_DB": str(tmp_path / "chat.sqlite3"),
        **env_changes,
    }
    settings = load_settings(env)
    settings.settings_file = tmp_path / "settings.local.json"
    web = tmp_path / "web"
    web.mkdir(exist_ok=True)
    (web / "index.html").write_text("<!doctype html><title>WatchTalk</title>")
    app = create_app(settings, web_root=web, eluvix_client=make_client(mock))
    return TestClient(app, base_url="http://127.0.0.1:8765"), app


# MARK: - Config and profile


def test_eluvix_profile_and_settings_without_static_tokens():
    profile = load_profile("eluvix")
    assert profile.section("stt")["service"] == "eluvix-router"
    assert profile.section("llm")["service"] == "eluvix-brain"
    assert profile.section("tts")["service"] == "eluvix-router"
    settings = load_settings(
        {"WATCHTALK_PROFILE": "eluvix", "ELUVIX_BRAIN_URL": "https://brain.test:3590/"}
    )
    assert settings.tokens == []
    assert settings.eluvix_brain_url == "https://brain.test:3590"
    assert settings.eluvix_router_url == "https://127.0.0.1:3588"


def test_settings_without_brain_still_require_static_tokens():
    with pytest.raises(ConfigError):
        load_settings({"WATCHTALK_PROFILE": "eluvix"})
    with pytest.raises(ConfigError):
        load_settings({"WATCHTALK_PROFILE": "fake", "WATCHTALK_TOKENS": ""})
    with pytest.raises(ConfigError):
        load_settings(
            {"WATCHTALK_PROFILE": "eluvix", "ELUVIX_BRAIN_URL": "https://brain.test",
             "WATCHTALK_TAILNET_URL": "https://not-ws.example/ws"}
        )


# MARK: - Protocol frames


def test_protocol_frames_carry_version_1():
    frames = [
        protocol.agent_route("local-router", "eluvix/fast-local"),
        protocol.approval_staged("a1", "delegate-work", "Delegate?", True, "2026-12-27T01:00:00Z"),
        protocol.approval_result("a1", "approved", True, status="approved"),
        protocol.complications_update("amber", 2, "2 pending", "2 tap", "2026-12-27T00:00:00Z"),
    ]
    assert all(f["protocol_version"] == 1 for f in frames)
    assert frames[0]["local"] is True and frames[0]["cost_usd"] == 0.0
    assert frames[3]["pending_approvals"] == 2


def test_parse_start_tier_and_approval_decide_validation():
    start = protocol.parse_start(start_message(options={"transcripts": False, "tier": "eluvix/fast-local"}))
    assert start.tier == "eluvix/fast-local"
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_start(start_message(options={"tier": "x" * 65}))
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_start(start_message(options={"tier": 7}))
    assert protocol.parse_approval_decide(
        {"type": "approval.decide", "protocol_version": 1, "approval_id": " a1 ", "decision": "rejected"}
    ) == ("a1", "rejected")
    for bad in (
        {"approval_id": "", "decision": "approved"},
        {"approval_id": "x" * 129, "decision": "approved"},
        {"approval_id": "a1", "decision": "maybe"},
        {"approval_id": 3, "decision": "approved"},
        {"decision": "approved"},
    ):
        with pytest.raises(protocol.ProtocolError):
            protocol.parse_approval_decide(bad)
    assert protocol.check_envelope(
        {"type": "approval.decide", "protocol_version": 1}
    ) == "approval.decide"
    with pytest.raises(protocol.ProtocolError):
        protocol.check_envelope({"type": "approval.decide", "protocol_version": 2})


# MARK: - Token verification cache


async def test_verify_watch_token_cache_expiry_and_revocation():
    mock = MockEluvix()
    now = [1000.0]
    client = make_client(mock, clock=lambda: now[0])
    principal = await client.verify_watch_token(JOSH)
    assert principal is not None and principal.tenant_id == "josh"
    assert principal.owner_key == "eluvix:josh"
    assert principal.router_api_key == "router-key-josh"  # gateway secret matched
    assert await client.verify_watch_token(JOSH) is principal
    assert mock.session_calls == 1  # cached
    now[0] += 31  # past the 30 s TTL
    mock.revoked.add(JOSH)
    assert await client.verify_watch_token(JOSH) is None
    assert mock.session_calls == 2
    # Non-Eluvix and unknown tokens never reach / never pass the Brain.
    assert await client.verify_watch_token(STATIC) is None
    assert await client.verify_watch_token("elx_brain_unknown_secret") is None


async def test_verify_watch_token_without_gateway_secret_gets_no_router_key():
    mock = MockEluvix()
    client = EluvixClient(brain_url="https://brain.test", transport=mock.transport())
    principal = await client.verify_watch_token(MOM)
    assert principal is not None and principal.router_api_key is None


def test_missing_ca_cert_fails_closed(tmp_path):
    with pytest.raises(FileNotFoundError):
        EluvixClient(brain_url="https://brain.test", ca_cert=tmp_path / "nope.pem")


# MARK: - Pairing proxy


def test_pair_redeem_injects_gateway_urls(tmp_path):
    mock = MockEluvix()
    client, _ = make_app(tmp_path, mock)
    response = client.post(
        "/pair", json={"code": "GOOD12", "platform": "wearOS", "device_model": "Pixel Watch"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token"] == JOSH and body["user_id"] == "josh"
    assert body["tailnet_url"] == "wss://tailnet.example/ws"
    assert body["tunnel_url"] == "wss://tunnel.example/ws"
    sent = json.loads(mock.requests[-1].content)
    assert sent == {"code": "GOOD12", "platform": "wearOS", "device_model": "Pixel Watch"}


def test_pair_rate_limit_trips_after_repeated_invalid_codes(tmp_path):
    mock = MockEluvix()
    client, _ = make_app(tmp_path, mock, WATCHTALK_AUTH_FAILURE_LIMIT="3")
    for _ in range(3):
        assert client.post("/pair", json={"code": "BADBAD"}).status_code == 401
    blocked = client.post("/pair", json={"code": "GOOD12"})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1
    assert mock.pair_calls == 3  # the blocked attempt never reached the Brain


def test_pair_404_without_brain_and_400_on_bad_body(tmp_path):
    mock = MockEluvix()
    settings = load_settings({"WATCHTALK_PROFILE": "fake", "WATCHTALK_TOKENS": STATIC})
    settings.settings_file = tmp_path / "settings.local.json"
    settings.push_store = tmp_path / "push.json"
    settings.voicemail_store = tmp_path / "voicemail"
    settings.chat_db = tmp_path / "chat.sqlite3"
    client = TestClient(create_app(settings), base_url="http://127.0.0.1:8765")
    assert client.post("/pair", json={"code": "GOOD12"}).status_code == 404
    client2, _ = make_app(tmp_path, mock)
    assert client2.post("/pair", content=b"not json").status_code == 400
    assert client2.post("/pair", json={"platform": "wearOS"}).status_code == 400


# MARK: - Voices and complications endpoints


def test_voices_advertises_eluvix_and_complications_are_tenant_isolated(tmp_path):
    mock = MockEluvix()
    client, _ = make_app(tmp_path, mock)
    voices = client.get("/voices", headers={"Authorization": f"Bearer {JOSH}"})
    assert voices.status_code == 200
    assert voices.json()["eluvix"]["enabled"] is True
    assert "eluvix/fast-local" in voices.json()["eluvix"]["tiers"]
    assert voices.json()["voice"] == "af_heart"

    josh = client.get("/complications", headers={"Authorization": f"Bearer {JOSH}"}).json()
    mom = client.get("/complications", headers={"Authorization": f"Bearer {MOM}"}).json()
    assert (josh["tenantId"], josh["pendingApprovals"], josh["shortText"]) == ("josh", 2, "2 tap")
    assert (mom["tenantId"], mom["pendingApprovals"], mom["shortText"]) == ("mom", 0, "OK")
    assert client.get(
        "/complications", headers={"Authorization": "Bearer elx_brain_nope_secret"}
    ).status_code == 401
    assert client.get("/complications").status_code == 401


def test_tenant_token_cannot_touch_single_user_state(tmp_path):
    mock = MockEluvix()
    client, _ = make_app(tmp_path, mock)
    auth = {"Authorization": f"Bearer {JOSH}"}
    assert client.get("/voicemails", headers=auth).json() == {"voicemails": []}
    assert client.get("/voicemail", headers=auth).status_code == 404
    assert client.delete("/voicemail/abc", headers=auth).status_code == 404
    assert client.post("/calls", headers=auth).status_code == 403


# MARK: - Router STT/TTS services


async def test_router_stt_posts_wav_with_local_only_ceiling():
    mock = MockEluvix()
    stt = EluvixRouterSTTService(
        base_url="https://router.test", api_key="router-key-josh", tenant_id="josh",
        transport=mock.transport(),
        settings=EluvixRouterSTTService.Settings(model="whisper-1", language="en"),
    )
    frames = [f async for f in stt.run_stt(b"\x00\x00" * 1600)]
    assert [type(f).__name__ for f in frames] == ["TranscriptionFrame"]
    assert frames[0].text == "How are my pods?"
    request = mock.requests[-1]
    assert request.url.path == "/api/v1/audio/transcriptions"
    assert request.headers["x-eluvix-model-ceiling"] == "local-only"
    assert request.headers["x-eluvix-tenant"] == "josh"
    assert request.headers["authorization"] == "Bearer router-key-josh"
    assert b"segment.wav" in request.content and b"whisper-1" in request.content


async def test_router_tts_resamples_22050_to_24k():
    mock = MockEluvix()
    mock.speech_rate = 22050
    tts = EluvixRouterTTSService(
        base_url="https://router.test", api_key="k", tenant_id="mom",
        transport=mock.transport(),
        settings=EluvixRouterTTSService.Settings(model="kokoro", voice="af_heart"),
    )
    frames = [f async for f in tts.run_tts("Hello", "ctx1")]
    assert frames and all(f.sample_rate == 24000 and f.num_channels == 1 for f in frames)
    total = sum(len(f.audio) for f in frames)
    assert abs(total - 2400 * 2) < 200  # 0.1 s at 24 kHz, resampled from 22.05 kHz
    request = mock.requests[-1]
    assert request.url.path == "/api/v1/audio/speech"
    assert json.loads(request.content)["voice"] == "af_heart"
    assert request.headers["x-eluvix-model-ceiling"] == "local-only"


def test_voice_sample_served_via_router(tmp_path):
    mock = MockEluvix()
    client, _ = make_app(tmp_path, mock)
    response = client.get(
        "/voices/af_heart/sample", headers={"Authorization": f"Bearer {JOSH}"}
    )
    assert response.status_code == 200
    assert response.content[:4] == b"RIFF"
    assert any(r.url.path == "/api/v1/audio/speech" for r in mock.requests)


# MARK: - Brain LLM service


async def _run_llm(mock, tier="eluvix/fast-local"):
    sent: list[dict] = []
    pushed: list = []

    async def send_control(message):
        sent.append(message)

    ctx = EluvixSessionContext(
        bearer_token=JOSH,
        principal=EluvixPrincipal(tenant_id="josh"),
        tier=tier,
        send_control=send_control,
    )
    llm = EluvixBrainLLMService(eluvix_client=make_client(mock), session_ctx=ctx)

    async def push(frame, direction=None):
        pushed.append(frame)

    llm.push_frame = push
    from pipecat.processors.aggregators.llm_context import LLMContext

    context = LLMContext()
    context.add_message({"role": "user", "content": "How are my pods?"})
    await llm._process_context(context)
    await asyncio.sleep(0.05)  # complications refresh task
    return sent, pushed


async def test_brain_llm_streams_tokens_route_and_approval():
    mock = MockEluvix()
    sent, pushed = await _run_llm(mock)
    assert mock.chat_payloads == [
        {"message": "How are my pods?", "scope": "auto", "voiceMode": True, "tier": "eluvix/fast-local"}
    ]
    types = [m["type"] for m in sent]
    assert types == ["agent.route", "approval.staged", "complications.update"]
    assert all(m["protocol_version"] == 1 for m in sent)
    assert sent[0]["local"] is True and sent[0]["model"] == "eluvix/fast-local"
    assert sent[1]["approval_id"] == "appr1" and sent[1]["voice_approvable"] is True
    text = "".join(getattr(f, "text", "") for f in pushed)
    assert text == "Pods are healthy."


async def test_brain_llm_barge_in_aborts_stream():
    started = asyncio.Event()
    aborted = asyncio.Event()

    async def slow_stream():
        yield b'data: {"type":"token","text":"Working "}\n\n'
        started.set()
        try:
            await asyncio.sleep(30)
            yield b'data: {"type":"token","text":"done"}\n\n'
        except asyncio.CancelledError:
            aborted.set()
            raise

    def handler(request):
        return httpx.Response(
            200, content=slow_stream(), headers={"content-type": "text/event-stream"}
        )

    client = EluvixClient(brain_url="https://brain.test", transport=httpx.MockTransport(handler))
    ctx = EluvixSessionContext(
        bearer_token=JOSH, principal=EluvixPrincipal(tenant_id="josh"), tier=None,
        send_control=None,
    )
    llm = EluvixBrainLLMService(eluvix_client=client, session_ctx=ctx)
    pushed = []

    async def push(frame, direction=None):
        pushed.append(frame)

    llm.push_frame = push
    from pipecat.processors.aggregators.llm_context import LLMContext

    context = LLMContext()
    context.add_message({"role": "user", "content": "Long task"})
    task = asyncio.create_task(llm._process_context(context))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert aborted.is_set()
    assert "".join(getattr(f, "text", "") for f in pushed) == "Working "


# MARK: - Full /ws session


class ThreadedServer:
    def __init__(self, app):
        self.port = free_port()
        config = uvicorn.Config(
            app, host="127.0.0.1", port=self.port, ws="websockets-sansio",
            lifespan="off", log_level="warning",
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=10)


async def test_ws_session_route_approval_and_complications(tmp_path):
    mock = MockEluvix()
    _, app = make_app(tmp_path, mock)
    speech = read_uplink_wav(FIXTURES / "question.wav")
    with ThreadedServer(app) as server:
        headers = {"Authorization": f"Bearer {JOSH}"}
        async with connect(
            f"ws://127.0.0.1:{server.port}/ws", additional_headers=headers, compression=None
        ) as ws:
            await ws.send(json.dumps(start_message(
                options={"transcripts": True, "tier": "eluvix/fast-local", "audio_codecs": ["pcm_s16le"]}
            )))
            seen: list[dict] = []

            async def collect_until(predicate, timeout=25):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    message = await asyncio.wait_for(ws.recv(), deadline - time.monotonic())
                    if isinstance(message, str):
                        frame = json.loads(message)
                        assert frame["protocol_version"] == 1, frame
                        seen.append(frame)
                        if predicate(frame):
                            return frame
                raise AssertionError(f"not seen; got {[f['type'] for f in seen]}")

            ready = await collect_until(lambda f: f["type"] == "session.ready")
            assert ready["voice"] == "af_heart"
            await collect_until(lambda f: f["type"] == "complications.update")
            # Speak: 20 ms PCM frames, then silence so VAD/STT segment ends.
            for start in range(0, len(speech), protocol.UPLINK_FRAME_BYTES):
                await ws.send(speech[start : start + protocol.UPLINK_FRAME_BYTES])
                await asyncio.sleep(0.02)
            for _ in range(75):
                await ws.send(bytes(protocol.UPLINK_FRAME_BYTES))
                await asyncio.sleep(0.02)
            await collect_until(lambda f: f["type"] == "agent.route")
            staged = await collect_until(lambda f: f["type"] == "approval.staged")
            assert staged["approval_id"] == "appr1" and staged["voice_approvable"] is True
            await ws.send(json.dumps({
                "type": "approval.decide", "protocol_version": 1,
                "approval_id": "appr1", "decision": "approved",
            }))
            result = await collect_until(lambda f: f["type"] == "approval.result")
            assert result["ok"] is True and result["decision"] == "approved"
            assert mock.decisions == [(JOSH, "appr1", "approved")]
            assert mock.chat_payloads and mock.chat_payloads[0]["tier"] == "eluvix/fast-local"
            await ws.send(json.dumps({
                "type": "session.end", "protocol_version": 1, "reason": "user_hangup",
            }))


def test_ws_rejects_profile_token_mismatch(tmp_path):
    from starlette.websockets import WebSocketDisconnect

    mock = MockEluvix()
    # Static token on the eluvix profile: no tenant identity for a Brain turn.
    client, _ = make_app(tmp_path, mock, WATCHTALK_TOKENS=STATIC)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"Authorization": f"Bearer {STATIC}"}):
            pass
    # Tenant token on a non-eluvix profile: never the single-user agent.
    client2, _ = make_app(tmp_path, mock, WATCHTALK_PROFILE="fake")
    with pytest.raises(WebSocketDisconnect):
        with client2.websocket_connect("/ws", headers={"Authorization": f"Bearer {JOSH}"}):
            pass


async def test_ws_approval_reject_extracts_nested_status(tmp_path):
    """Brain /decide returns nested {'approval': {'id': ..., 'status': 'rejected'}}."""
    mock = MockEluvix()

    async def fake_decide_approval(bearer_token, approval_id, decision):
        mock.decisions.append((bearer_token, approval_id, decision))
        return 200, {"approval": {"id": approval_id, "status": "rejected"}}

    mock.decide_approval = fake_decide_approval  # type: ignore[assignment]
    _, app = make_app(tmp_path, mock)
    with ThreadedServer(app) as server:
        headers = {"Authorization": f"Bearer {JOSH}"}
        async with connect(
            f"ws://127.0.0.1:{server.port}/ws", additional_headers=headers, compression=None
        ) as ws:
            await ws.send(json.dumps(start_message(
                options={"transcripts": True, "tier": "eluvix/fast-local", "audio_codecs": ["pcm_s16le"]}
            )))
            seen: list[dict] = []

            async def collect_until(predicate, timeout=15):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    message = await asyncio.wait_for(ws.recv(), deadline - time.monotonic())
                    if isinstance(message, str):
                        frame = json.loads(message)
                        seen.append(frame)
                        if predicate(frame):
                            return frame
                raise AssertionError(f"not seen; got {[f['type'] for f in seen]}")

            await collect_until(lambda f: f["type"] == "session.ready")
            await collect_until(lambda f: f["type"] == "complications.update")
            seen.clear()
            await ws.send(json.dumps({
                "type": "approval.decide", "protocol_version": 1,
                "approval_id": "appr-2", "decision": "rejected",
            }))
            result = await collect_until(lambda f: f["type"] == "approval.result")
            assert result["ok"] is True
            assert result["decision"] == "rejected"
            assert result["status"] == "rejected"
            assert mock.decisions == [(JOSH, "appr-2", "rejected")]
            await collect_until(lambda f: f["type"] == "complications.update")
            await ws.send(json.dumps({
                "type": "session.end", "protocol_version": 1, "reason": "user_hangup",
            }))
