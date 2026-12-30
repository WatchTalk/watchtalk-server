# WatchTalk Server Canonical Specification

This root `SPEC.md` is the concise, strict-lintable contract for `WatchTalk/watchtalk-server`. The complete cross-repository narrative design remains in [docs/SPEC.md](docs/SPEC.md).

## Purpose & Scope

`watchtalk-server` hosts the Python Pipecat voice pipeline that answers calls from the standalone Apple Watch app over WebSocket wire protocol version 1 (`wss://`). Provider selection is strictly a server-side concern via `WATCHTALK_PROFILE` (`local`, `eluvix`, or `fake`).

In `WATCHTALK_PROFILE=eluvix` (`server/profiles/eluvix.toml`), the server operates as a stateless, multi-tenant voice gateway:

- **Identity & pairing (Brain `:3590`):** Clients exchange a 6-character pairing code via `POST /pair` (proxied to `POST <ELUVIX_BRAIN_URL>/api/v1/auth/pair/redeem`) and receive `tailnet_url` / `tunnel_url`. Authenticated requests carry a revocable `elx_brain_*` bearer token verified against `GET <ELUVIX_BRAIN_URL>/api/v1/watch/session` and cached in memory by SHA-256 hash for 30 s (max 512 entries).
- **Audio routing (Router `:3588`):** `EluvixRouterSTTService` sends in-memory 16 kHz mono WAV segments (`io.BytesIO`) to `POST /api/v1/audio/transcriptions` (`model="whisper-1"`). `EluvixRouterTTSService` posts clause text to `POST /api/v1/audio/speech` (`model="kokoro"`), decodes WAV in memory, folds stereo, resamples to 24 kHz mono PCM16, and streams 40 ms frames. Every Router call sends `x-eluvix-model-ceiling: local-only`, `x-eluvix-hops: 1`, and `X-Eluvix-Tenant`.
- **Stateless zero-WAV multi-tenancy:** Authenticated tenant sessions disable disk WAV segment recording (`_start_recording` returns `None`) and skip single-user SQLite call-thread logging (`_open_call_log`). Single-user endpoints isolate tenants (`GET /voicemails` returns empty, `GET/DELETE /voicemail` returns `404`, `POST /calls` returns `403`).
- **Phase 8 Wire v1 control frames:** `EluvixBrainLLMService` streams SSE from `POST <ELUVIX_BRAIN_URL>/api/v1/chat` (`voiceMode: true`) and relays `agent.route`, `approval.staged` (carrying `voice_approvable`; when `false`, `PASSKEY_LINE` is appended for phone Passkey tap), and `complications.update`. Clients respond with `approval.decide` (`approved` or `rejected`) and receive `approval.result`. Voice approval gating uses `voice_approvable` on `approval.staged` rather than a separate `voice_approve` message type.

## Anti-Erosion & Module Boundaries

- **Pure wire contract:** `server/watchtalk_server/protocol.py` contains only constants, frame builders, and validators with zero I/O or Pipecat imports.
- **Eluvix adapter seam:** `server/watchtalk_server/eluvix.py` isolates Brain `:3590` and Router `:3588` HTTP/SSE calls from session lifecycle code in `session.py` and FastAPI routing in `app.py`.
- **Cohesive functions:** New handlers and protocol validators should stay concise (`<= 80` lines) with explicit dependency injection (`transport` for `httpx.MockTransport` tests).
- **Zero secrets in repo:** Runtime credentials and endpoints (`WATCHTALK_TOKENS`, `ELUVIX_BRAIN_URL`, `ELUVIX_ROUTER_URL`, `ELUVIX_ROUTER_API_KEY`, `ELUVIX_CA_CERT`, `ELUVIX_WATCHTALK_GATEWAY_SECRET`) live only in git-ignored `.env`.

## Edge & Error Cases

- **Missing CA bundle (fail closed):** If `ELUVIX_CA_CERT` is set to a nonexistent path, `EluvixClient` raises `FileNotFoundError` at startup. TLS verification is never disabled and `trust_env=False` prevents proxy leakage.
- **Authentication failure & rate limit:** Missing, malformed, revoked, or unknown bearer tokens receive HTTP `401` (`WWW-Authenticate: Bearer`) before WebSocket upgrade. Repeated failures beyond `WATCHTALK_AUTH_FAILURE_LIMIT` (default `5` in `60` s) return HTTP `429` with `Retry-After`.
- **Pairing errors:** `POST /pair` returns `404` when `ELUVIX_BRAIN_URL` is unset, `400` on invalid JSON or missing string `code`, `413` above `8192` bytes, and `502` on Brain transport failure.
- **Invalid wire frames:** Oversized text frames (`> 16384` bytes), unsupported protocol versions (close `4001`), unsupported audio formats (close `4002`), missing `session.start` within `5` s (close `4008`), or invalid `approval.decide` payloads return structured `error` frames without leaking tokens or transcripts.

## Worked Input/Output Examples

### Example 1: Verify protocol constants and Eluvix unit suite

**Command:**
```bash
uv run --directory server pytest tests/test_eluvix_integration.py -q
```

**Expected Output:**
```text
20 passed
```

**Exit code:** `0`

### Example 2: Reject unauthenticated WebSocket upgrade

**Request:**
```http
GET /ws HTTP/1.1
Host: 127.0.0.1:8765
Upgrade: websocket
Connection: Upgrade
```

**Expected Response:**
```http
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Bearer
```

**Exit code:** `0` (HTTP client receives `401`; no WebSocket upgrade occurs.)

### Example 3: Validate `approval.staged` frame emitted for tap-only approval

**Input:**
Brain SSE event `{"type":"approval_card","approval":{"id":"apr_1","kind":"deploy","title":"Restart prod"},"voiceApprovable":false}`

**Expected Output:**
```json
{
  "type": "approval.staged",
  "protocol_version": 1,
  "approval_id": "apr_1",
  "kind": "deploy",
  "title": "Restart prod",
  "voice_approvable": false
}
```
And the spoken turn appends `" Queued on your phone for a Passkey tap."`.
