---
name: release
description: Release, install and roll back the WatchTalk server (scope server) the one uniform way. Use when the owner asks what is unreleased, to release or ship the server, cut a version, install a server release, branch or pull request on this Mac, roll back, or fix a release that did not publish; also /release.
---

# Release

This repository has one scope, `server`, released the same way as the
Watch app in [watchtalk-watchos](https://github.com/WatchTalk/watchtalk-watchos). The scripts and CI do the fixed
steps; this skill picks the version, writes the release pull request, and
asks the owner at the two gates: merging, and installing on this Mac.

```text
/release server -> scripts/release.py prepare -> release PR -> owner: "merge" -> release.yml tags -> server.yml
                                                               -> owner: "install" -> server/bin/watchtalk-service install X.Y.Z
```

Read `docs/RELEASING.md` first; it is the contract this skill follows.

| Scope | Changelog | Publishes | On this Mac |
| --- | --- | --- | --- |
| `server` | `server/CHANGELOG.md` | GitHub Release | `watchtalk-service` |

The installer, run from the root of a checkout, is
`server/bin/watchtalk-service`. It takes `install X.Y.Z`,
`install --ref <ref>`, `install --pr <n>`, `rollback`, `status`, `restart`
and `logs`.

## Gates (never skip)

- Merge a pull request only after the owner says to merge that one.
- Install on this Mac or restart a launch agent only after the owner says
  yes for that version. `watchtalk-service` keeps the installed `.venv` across
  installs (macOS privacy grants are tied to its Python), so never recreate it.
- Do not push release tags by hand. `release.yml` tags on merge; if it did
  not, use the fallback below.

## /release status

```sh
python3 scripts/release.py status
```

Report the scope's version, whether it is tagged, unreleased entries, and code
commits since the last tag. A scope with commits but no entries needs entries
before it can be released; offer to write them from the commit subjects.

## /release server [patch|minor|major|X.Y.Z]

1. `git fetch origin`, then work in a new worktree from `origin/main` on
   branch `release/<scope>-vX.Y.Z` (for example `release/server-v0.7.0`).
2. Read `## [Unreleased]`. Without a bump given: `major` for a breaking
   change to the wire protocol, `minor` for any `Added`, else `patch`. State
   the choice and why in one line.
3. Protocol check: an entry that changes `docs/SPEC.md` section 6 (the
   wire protocol) must name the Watch app version it needs. If that version
   is unreleased in watchtalk-watchos, say which release comes first.
4. `python3 scripts/release.py prepare server <bump>`. It raises the version
   (and `uv.lock`) and moves the entries into
   `## [X.Y.Z] - <today>` with its links. Check the diff.
   The regression gate: from `server/` in the release worktree,
   with no Watch call in progress (it shares Ollama; about 10 minutes), run
   the suite against the newest baseline in `evals/baselines/` (with none yet,
   drop `--against` and `--gate` and only `--save` the first one):

   ```sh
   uv run watchtalk-eval --speed --against evals/baselines/watchtalk-server-<previous>.json --gate \
     --save evals/baselines/watchtalk-server-X.Y.Z.json
   ```

   If it prints `GATE FAILED`, stop: do not open the pull request. Tell the
   owner the cases that dropped (the run's calls and replies are in
   `evals/runs/`) and ask whether to release anyway. Otherwise the new
   baseline goes in the release commit, and its pass rate and tool-turn
   median go in the pull request body.
5. Commit `[<scope>] Release X.Y.Z`, push, and open the pull request. Body:
   the release notes, and "Merging tags `<scope>/vX.Y.Z` and publishes it."
6. Wait for the checks: `gh pr checks <n> --watch`. Then tell the owner it is
   ready and stop until they say merge.
7. After merging: find the Release run for the merge commit and watch it.

   ```sh
   gh run list --workflow release.yml --limit 3
   gh run watch <id> --exit-status
   gh release view <scope>/vX.Y.Z
   ```

8. Ask once, "Install server X.Y.Z on this Mac now? It restarts
   the `watchtalk-server` launch agent." On yes, run
   `server/bin/watchtalk-service install X.Y.Z`, then `status`, and report the
   version and commit `/healthz` answers.

## Install a branch or pull request on this Mac

For testing before a merge, with the owner's yes:

```sh
server/bin/watchtalk-service install --pr <n>
server/bin/watchtalk-service install --ref origin/main   # back to main
server/bin/watchtalk-service install X.Y.Z               # back to a release
server/bin/watchtalk-service rollback                    # swap with the copy before
```

A branch installs as `X.Y.Z+<commit>` in its own release folder.

## When a release did not publish

- `release.yml` did not tag (no version raise, missing changelog section):
  fix on `main` through a pull request, or, for a version already on `main`
  with its section, `gh workflow run release.yml -f scope=<scope>`.
- The tag exists but publishing failed: read the failed run
  (`gh run view <id> --log-failed`), fix through a pull request, then re-run
  the failed jobs of that Release run (`gh run rerun <id> --failed`); the
  publish job checks out the tag, so a fix that must be in the release needs
  a new patch version instead.
- A changelog check failed on a pull request: add the entry, or the owner
  labels it `no-changelog` (docs-only or internal changes).
