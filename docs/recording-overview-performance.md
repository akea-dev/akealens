# Recording Integrity overview benchmark

Development machine, WSL Ubuntu, Python 3.12, SQLite on Linux temporary storage, headless Chromium. No Pi or physical camera was used. Run `PYTHONPATH=source python tests/measure_overview.py` with the CI test dependencies. The comparison baseline 6de6457 belongs to the private development history. The command measures the checked-out revision.

Two synthetic cameras each have 120 episodes per day for 30 days, six notifications per episode, every sixth episode partial. The clock and all 43,200 receipts are fixed. One warmup then 11 requests per case. Figures are median / p95 in milliseconds (nearest rank, so p95 is the slowest of 11). The first column times an authenticated Flask request through Chromium DOM insertion, local timestamp formatting and a visible incidents heading with actual server-rendered cards. External assets, network transfer, cold template compilation and video playback are excluded. SQL includes result conversion through the shared query helpers. Wait measures their Python lock acquisition. SQLite busy time is included in SQL.

| Range | Version | Overview | Server | SQL | Lock wait | Longest query |
|---|---|---:|---:|---:|---:|---:|
| 24 h | Before | 129 / 161 | 63 / 93 | 19 / 20 | .01 / .02 | 7 / 8 |
| 24 h | After | 38 / 40 | 15 / 16 | 7 / 7 | .01 / .01 | 2 / 2 |
| 7 days | Before | 224 / 317 | 153 / 238 | 112 / 180 | .02 / .05 | 48 / 104 |
| 7 days | After | 87 / 105 | 65 / 84 | 44 / 63 | .03 / .04 | 3 / 20 |
| 30 days | Before | 602 / 711 | 533 / 582 | 490 / 538 | .03 / .04 | 219 / 229 |
| 30 days | After | 297 / 309 | 275 / 285 | 206 / 216 | .09 / .11 | 20 / 29 |
| 24 h, one camera | Before | 95 / 101 | 41 / 46 | 10 / 12 | .01 / .03 | 3 / 4 |
| 24 h, one camera | After | 31 / 33 | 11 / 11 | 5 / 5 | .01 / .01 | 2 / 2 |
| 24 h, concurrent writes | Before | 154 / 207 | 74 / 96 | 22 / 29 | .02 / 7.65 | 7 / 8 |
| 24 h, concurrent writes | After | 36 / 53 | 15 / 31 | 7 / 15 | .01 / 7.31 | 2 / 8 |

Default response size fell from 493,953 to 121,113 bytes. The concurrency case updates a verification timestamp in the real integrity transaction and camera motion time on the shared connection every 50 ms plus write time. No lock failures observed. Paired writes took 17 / 40 ms before (25 pairs) and 16 / 29 ms after (6 pairs during the shorter run). This is a contention simulation, not a measurement of recording on hardware. Check actual clip continuity, storage latency and the roughly one-second default target on Pi 4 separately.
