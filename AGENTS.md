# Working on Akealens

## Priorities and ownership

Protect ongoing recording, archived media, recoverability, access control and privacy first. Keep the design understandable for one maintainer. Measure CPU across all cores, memory, writes, network use and camera sessions on a Raspberry Pi 4 when a change could affect them. Preserve the camera video and original audio where the selected format supports them.

- The supervisor owns camera worker lifetimes. Keep connection tests explicit and local to the affected cameras. Disabled cameras must stay quiet across restarts and configuration changes.
- The controller owns event qualification, rotation, active state, retries and journal acknowledgement. Preserve pre-roll, post-roll and pending segments until the durable handoff. Verify controlled shutdown, interruption, delayed storage and recovery. Separate unverified coverage from proven loss.
- Archive, playback, export, diagnostics and simulations must leave capacity for capture. Account for deferred work, multiple rotations and time to publication. Keep safety limits and test simultaneous completions. Check that mocks intercept the code that actually runs.
- Enforce permissions on the server for each action, including revoked sessions, bulk operations, Federation and Home Assistant. Use encrypted storage for secrets. Keep credentials, addresses, private recordings and unredacted diagnostics out of logs, tests and public artifacts.
- Keep navigation lightweight, responsive, keyboard and touch accessible. Check administrator and user flows, all supported languages, long labels, help and actionable errors. Avoid background work for hidden views.

## Development and verification

Use an isolated Linux environment and synthetic or explicitly authorized disposable data. From the repository root, follow [CONTRIBUTING.md](CONTRIBUTING.md) for dependencies. Typical checks are

```sh
python -m unittest discover -s tests
python tests/ui_matrix.py
TEST_LANG=th TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
TEST_TURN=1 TEST_LANG=en TEST_ROLE=user TEST_MOBILE=1 python tests/test_browser_mock.py
PYTHONPATH=source:tests python tests/measure_integrity.py
docker build -f Dockerfile -t akealens:smoke source
bash tests/image/smoke.sh
bash tests/image/active.sh
python3 tests/image/release.py
bash tests/image/publish.sh --dry-run
```

Use the native ARM64 and AMD64 jobs and the RTSP lab for release changes. Distinguish physical hardware, browser emulation, synthetic inputs and outstanding field validation. Document the exact commit, conditions, results and limits. Test on a stopped copy with matching keys before changing an installation. Keep independent backups and a verified rollback path.

## Compatibility and collaboration

RC1 (1.0.0, build 26Q4.1-rc.1, schema 27) is the forward compatibility baseline. Preserve accounts, exclusions, assignments, configuration, archives and pending work. Add consecutive transactional migrations and test fresh installs, upgrades, repeat startup, backup and rollback. See [UPDATE.md](UPDATE.md).

Use focused branches and reviewed pull requests to main. Preserve unpublished work. Use English for project documentation and GitHub. Link issues, explain decisions and limitations, update affected guides and examples, and retain licenses and notices. Close work only when its acceptance criteria are verified.

Keep VERSION, BUILD, RELEASE_TAG, application constants, image labels and Compose defaults consistent. Beta and RC releases use the matching moving channel and GitHub prerelease flag. Only stable releases update latest. Never reuse a version tag. Follow [the distribution review](docs/DISTRIBUTION.md) for source, risk, commit, artifact and public digest checks.
