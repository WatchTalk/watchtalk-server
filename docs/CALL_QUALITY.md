# Call-quality baseline

The owner's call-quality targets, the baseline they are judged against, and
the thresholds that flag a degradation. The web app's Calls and Benchmark
pages judge against these numbers; their copy in code is
`server/watchtalk_server/targets.py`, and `server/tests/test_targets.py`
checks that the two agree. The physical-Watch latency check D5 is in the
Watch app's [DEVICE_TESTING.md](https://github.com/WatchTalk/watchtalk-watchos/blob/main/docs/DEVICE_TESTING.md#d5-latency-20-turns-per-profile).

Fixture benchmark (`uv run watchtalk-benchmark --repeat 5`,
[server README](../server/README.md#benchmark)), `local` profile on the
test Mac (M1 Ultra), test client over `localhost`, not a Watch. Server `f32ec36`; Whisper large-v3-turbo, Ollama
`qwen3.6:35b-mlx`, Kokoro `af_heart`. MLflow experiment `watchtalk-sessions`,
`tags.benchmark = '20261124T031803Z'`, 2026-11-23.

| Fixture | Sessions | Turns | Answer rate | False cancels | Cut off | p50 ms | p90 ms | Max ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `quiet-question` | 5 | 5 | 100% | 0 | 0 | 1297 | 1687 | 1687 |
| `background-voices` | 5 | 30 | 70% | 9 | 16 | 999 | 1752 | 2034 |
| `barge-in` | 5 | 10 | 100% | 0 | 5 | 1189 | 1319 | 1377 |
| `tool-question` | 5 | 5 | 100% | 0 | 0 | 1433 | 1666 | 1666 |

- p50, p90 and max are nearest-rank `first_audio_ms` over each fixture's
  pooled turns. All fixtures except `background-voices`, pooled: p50 1256 ms,
  p90 1645 ms over 20 turns.
- `background-voices` reproduces per session 50-83% answered, with
  1-3 false cancels and 2-4 replies cut off within about 0.3 s of starting.
  `barge-in`'s one cut-off reply per session is the intended barge-in.
- `tool-question` called `current_time` in 5 of 5 sessions, with no tool
  errors. No ordering violations in any session.
- Watch calls in the server log before session runs existed, 2026-11-22 to
  2026-11-24 (mixed server commits, room not recorded): 22 sessions, 71/77
  turns answered (92%), 6 false cancels, `first_audio_ms` p50 2292, p90 4796,
  max 15409 (a `list_todos` timeout), 49 of 71 turns over 2 s.
- Why those turns are slow: 16 waited about 3 s for a turn Smart Turn judged
  unfinished (p50 4726). Of the other 55, all 28 tool turns were over
  2 s (p50 2293, p90 3600) and 5 of 27 turns without a tool were
  (p50 1210, p90 2357).
- The Watch baseline is the first week with at least 20 turns in the
  `source = 'watch'` runs in `watchtalk-sessions`.

Targets and degradation thresholds (owner decision 2026-11-24). A
target is a fixed bar; a flag compares with the baseline. Nothing alerts
automatically: read the weekly numbers on the dashboard's Calls page and the
benchmark's on its Benchmark page (server README, "Web app"). MLflow's own
charts show one point per call and cannot give a week's numbers. The
dashboard's copy of these numbers is `server/watchtalk_server/targets.py`; change
both together.

| Measure | Target | Flag a degradation when |
| --- | --- | --- |
| Watch `first_audio_p90_ms`, weekly | under 2000 ms | weekly p90 up more than 500 ms on the baseline |
| Watch answer rate, quiet room, weekly | at least 95% | down more than 5 points on the baseline |
| Benchmark `quiet-question`, `tool-question`, `barge-in` | 100% answered, p90 under 2000 ms | any miss, or p90 up more than 300 ms on the baseline |
| Benchmark `background-voices` | none yet | answer rate below 70% (this baseline) |

Judge a week only when it has at least 20 turns; with fewer, p90 is close
to the single slowest turn.
