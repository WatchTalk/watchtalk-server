# Changelog

All notable changes to the WatchTalk server are recorded here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the
server uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Releases are tagged `server/vX.Y.Z`; see "Releasing" in
[README.md](README.md#releasing).

A change to the Watch wire protocol (`../docs/SPEC.md` section 6) names the
Watch app build it needs; the Watch app's changelog is in
[watchtalk-watchos](https://github.com/WatchTalk/watchtalk-watchos/blob/main/CHANGELOG.md). A change that needs a new setting in `.env` or a new
model pulled into Ollama says so.

## [Unreleased]

### Added

- Eluvix profile (Phase 8): multi-tenant WatchTalk gateway to an Eluvix
  Brain (`ELUVIX_BRAIN_URL`, :3590) and Router (`ELUVIX_ROUTER_URL`, :3588).
  `POST /pair` redeems 6-character pairing codes, `elx_brain_*` voice tokens
  are verified against the Brain (30 s cache), `GET /complications` proxies
  tenant complications, and Wire v1 gains `agent.route`, `approval.staged`,
  `approval.result`, `complications.update` and client `approval.decide`
  frames plus `options.tier` on `session.start` (all `protocol_version: 1`;
  older clients ignore the new server frames). STT/TTS/agent turns go
  through the Router/Brain only. Needs the new `ELUVIX_*` settings in `.env`
  (see `.env.example`); unset, behaviour is unchanged. Watch app: a build
  that understands the new frames shows route badges, wrist approvals and
  complications; older builds keep working without them.

### Changed

- Dependencies: fastapi 0.165.1, langchain-ollama 1.2.0 and soxr 1.2.0.
- Dependencies updated: fastapi 0.167.0, langchain 1.6.0, mlflow-tracing
  3.18.1 and fusetools 1.1.0.
- Web app dependencies: React 19.3, React Router 8.5.5, Vite 8.4.4, Kumo
  2.22 and TypeScript 7.1.

### Fixed

- Eluvix `_decide_approval` now reads nested `body["approval"]["status"]`
  before falling back to top-level `body["status"]`.

### Security

- filelock is 4.3.0, which fixes its lock-sharing and lock-recovery
  advisories (a dependency of the model libraries).
- A check-in that rings about the most overdue chore skips a chore whose name
  is longer than 100 characters or not printable.
- New todos are written as plain text: links, images and HTML copied from a
  tool's result are removed, so the notes app cannot load a remote image.
- The chat and call history database (`chat.sqlite3` and its WAL files) is
  owner-only (0600), like the other stores. An existing file is narrowed when
  the server next opens it.
- Removing a Watch's bearer token from `WATCHTALK_TOKENS` also removes its
  push registrations at the next start, so it gets no more rings or voicemail
  alerts. A Watch registered before this version is covered once it
  registers again (each launch).
- Scheduled calls sent in the old two-rule format get the same checks as any
  other.
- A write to the web app from a browser that sends no `Sec-Fetch-Site` is
  refused when its `Origin` is another site.
- The release workflow pins its actions to commit SHAs.
- Changing the HealthSync URL in Settings needs the token entered again, so a
  saved token is never sent to a new address.
- Wave 4.1 audit hardening: rings and voicemail alerts go only to the owning
  static-token Watch (tenant devices no longer receive single-user rings or
  alerts), with per-owner and total push-device caps; pairing/Brain guess
  limiting counts parallel attempts immediately; request bodies are
  stream-capped; `CF-Connecting-IP` is trusted only from a loopback peer and
  a non-loopback bind now needs `WATCHTALK_ALLOW_NON_LOOPBACK=1` in `.env`;
  sessions and per-session background tasks are capped (over-cap sessions
  get 503); the installer checksum must name the exact tarball; `/healthz`
  shows version/commit only to loopback callers; and pairing no longer
  derives a fallback URL from the `Host` header (configure the tailnet or
  tunnel URL instead).

## [0.6.0] - 2026-12-07

### Added

- First public release.

[Unreleased]: https://github.com/WatchTalk/watchtalk-server/compare/server/v0.6.0...main
[0.6.0]: https://github.com/WatchTalk/watchtalk-server/releases/tag/server/v0.6.0
