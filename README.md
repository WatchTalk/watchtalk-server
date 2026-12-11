<p align="center">
  <img src="docs/images/voice-loop.webp" alt="The Watch streams your voice to a Pipecat pipeline on a Mac: speech to text, the agent, text to speech, and back to the Watch." width="860">
</p>

<h1 align="center">WatchTalk server</h1>

<p align="center">
  <b>The voice agent your Apple Watch calls.</b><br>
  It answers in about a second and a half, uses real tools, and runs on your Mac.
</p>

<p align="center">
  <a href="https://collierking.com/talks/watchtalk/">Talk</a> ·
  <a href="https://collierking.com/decks/watchtalk/">Slides</a> ·
  <a href="server/README.md">Server guide</a> ·
  <a href="docs/SPEC.md">Design</a> ·
  <a href="https://github.com/WatchTalk/watchtalk-watchos">Watch app</a>
</p>

WatchTalk is a standalone Apple Watch app that places a call to a voice
agent on your own Mac: open models for listening, thinking and speaking,
your own tools, and no phone needed in your hand. It was shown at
[AIMUG](https://collierking.com/talks/watchtalk/) in December 2026.

This repository is the server. The Watch app is in
[watchtalk-watchos](https://github.com/WatchTalk/watchtalk-watchos).

## What it does

![Seven tools: weather, todos, meals, workouts, Wikipedia, chores and domain checks.](docs/images/what-it-does.webp)

- **A voice pipeline on the Mac.** A [Pipecat](https://github.com/pipecat-ai/pipecat)
  pipeline turns your words into text, hands them to a LangChain agent with
  tools, and speaks the reply as it streams back. Talk over it, and it stops.
- **It calls you, too.** A schedule, an alert or a script on the Mac rings
  the Watch; let it ring out and it leaves a voicemail.
- **It stays yours.** Every model runs on the Mac, with no hosted provider
  or API key. The Watch reaches it over your tailnet or a Cloudflare Tunnel
  behind Access.

![About 1.4 seconds from your last word to its first, stage by stage.](docs/images/latency.webp)

## Run it

You need a Mac with Apple Silicon, Python 3.13 with
[uv](https://docs.astral.sh/uv/), Node 22 with pnpm, and
[Ollama](https://ollama.com).

```sh
cd server && uv sync --frozen && cp .env.example .env && uv run watchtalk-server
```

Profiles, models, tokens, the web app and installing it as a launch agent
are in [server/README.md](server/README.md). To reach it from the Watch,
give the Mac a `wss://` address: Tailscale through the iPhone, or a
Cloudflare Tunnel that also works without it
([details](server/README.md#reaching-the-server-from-the-watch-spec-section-9)).

![Route options: Tailscale via the iPhone, Cloudflare via the iPhone, Cloudflare direct.](docs/images/route-options.webp)

Then set up the Watch app: see the
[watchtalk-watchos setup](https://github.com/WatchTalk/watchtalk-watchos/blob/main/docs/SETUP.md).

## Watching it work

Every turn is traced in MLflow, and a web app on the Mac tracks each call
against its goals: does it answer, and how fast.

<table>
  <tr>
    <td><img src="docs/images/web-calls.webp" alt="The web app's Calls page: answer rate and reply start time by week, with releases marked."></td>
    <td><img src="docs/images/mlflow-todo-trace.webp" alt="An MLflow trace of one turn: the model call and the complete_todo tool."></td>
  </tr>
</table>

More in [server/README.md](server/README.md): the
[web app](server/README.md#web-app) and
[agent traces](server/README.md#agent-traces-mlflow).

## Docs

| Doc | What's in it |
| --- | --- |
| [server/README.md](server/README.md) | Server, profiles, tools, web app, routes |
| [docs/SPEC.md](docs/SPEC.md) | The design, protocol and decisions (both repos) |
| [docs/CALL_QUALITY.md](docs/CALL_QUALITY.md) | Call-quality baseline and targets |
| [docs/RELEASING.md](docs/RELEASING.md) | Versions, changelog, publishing |
| [THREAT-MODEL.md](THREAT-MODEL.md) | Threat model (both repos) |

## Releases

The server is released with `/release` or `scripts/release.py`; see
[docs/RELEASING.md](docs/RELEASING.md).

## License

[MIT](LICENSE). The bundled Inter and IBM Plex Mono fonts in
`server/web/src/design/fonts/` are under the SIL Open Font License 1.1.
