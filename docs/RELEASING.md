# Releasing

The server is released the same way as the
[Watch app](https://github.com/WatchTalk/watchtalk-watchos/blob/main/docs/RELEASING.md). Ask an agent to
`/release` (the skill in `.claude/skills/release/`, linked for Codex from
`.agents/skills/`), or follow these steps.

```text
[release.py prepare] -> release PR -> merge -> [release.yml: tag <scope>/vX.Y.Z] -> publish job
```

| Scope | Version source | Changelog | Publish job |
| --- | --- | --- | --- |
| `server` | `server/pyproject.toml` | `server/CHANGELOG.md` | `server.yml` |

- Versions follow [SemVer](https://semver.org/spec/v2.0.0.html); changelogs
  follow [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). A pull
  request that changes what a scope ships adds a line under its
  `## [Unreleased]` (`changelog.yml`; docs and tests need none; Dependabot PRs are
  exempt; the label `no-changelog` skips it).
- `python3 scripts/release.py status` shows the scope's version, tag,
  unreleased entries and code commits since the last tag.
- `python3 scripts/release.py prepare <scope> <patch|minor|major|X.Y.Z>`
  raises the version and moves the entries into `## [X.Y.Z] - <date>`. That
  change goes through a pull request like any other.
- Merging it tags the merge commit: `release.yml` tags the scope when its
  version rose and has its changelog section, then runs the publish job. For a version already on `main` that has no tag, run the Release
  workflow by hand with the scope. A pushed tag still runs the publish job on
  its own.
- The server is checked on Linux on every pull request that changes it, and
  again before publishing; it publishes a GitHub Release with the tarball and
  its `.sha256`.
- On the Mac, `server/bin/watchtalk-service` takes `install X.Y.Z |
  --ref <ref> | --pr <n>`, `rollback`, `status`, `restart` and `logs`. It
  restarts the launch agent, waits for `/healthz` to report the new version,
  and goes back to the previous copy when it does not.
