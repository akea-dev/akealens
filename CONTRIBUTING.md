# Contributing to Akealens

Bug reports, documentation fixes, translations and code changes are welcome. Please use English for shared project documentation and include enough context for someone without your camera setup to follow along.

## Report a problem or suggest a feature

Search [existing issues](https://github.com/akea-dev/akealens/issues) first. If you find a match, add any new evidence there. Otherwise, [report a bug](https://github.com/akea-dev/akealens/issues/new?template=bug_report.yml) or [suggest a feature](https://github.com/akea-dev/akealens/issues/new?template=feature_request.yml).

Tried Akealens with a camera? Check the [compatibility table](COMPATIBILITY.md) and [report your result](https://github.com/akea-dev/akealens/issues/new?template=camera_compatibility.yml). Successful tests and partial results are welcome.

**Issues and pull requests are public.** For suspected vulnerabilities, follow the [security policy](SECURITY.md). Use synthetic footage and fictional names in examples. Remove credentials, camera URLs, addresses, personal details and identifying images or audio. Keep environment files, databases and full diagnostic bundles private.

For a recording issue, describe the event, the expected time range and what you could play back. Distinguish an alert from a confirmed gap in the saved video. For a larger change, discuss the use case in an issue before starting work.

## Prepare a change

Check the request, milestone, affected versions and target branch first. The default branch is `main`.

| Change | Starting point | Open the PR against |
|---|---|---|
| 1.0.0 stabilization or 1.0.x maintenance | Current appropriate revision of `main` | `main` |
| Production hotfix | Compare the deployed tag with `main` and isolate the fix if they differ | `main` |
| New feature, refactoring or 1.1-only bug | Current `develop` | `develop` |
| Stable changes for the next version | `main` | `develop` |

1. Fork the repository and create a short-lived branch from the selected revision. Update long-running feature branches with `develop` and retest before integration.
2. Work in an isolated test environment with separate data, keys and storage. Use the [LAN installation guide](docs/INSTALLATION.md) for a local Docker build.
3. Preserve existing recordings and configuration on upgrades. Consider CPU, RAM, disk writes and network traffic on Raspberry Pi hardware.
4. Fix shared bugs in the oldest affected supported line first and include a regression test. For interface changes, update the relevant translations and check both mobile and desktop layouts. Update documentation when behavior changes.

After each hotfix, verify that `develop` contains the commit and that the regression test passes there. Report pending integration or validation explicitly. Check interface semantics, refactorings and migrations, adapting the fix to the new architecture as needed. Preserve RC1 compatibility and test upgrades from supported 1.0.x versions.

Follow the [synchronization guide](docs/BRANCHES.md) for reviews and conflicts. Urgent 1.0.x releases can proceed independently. Before releasing from `develop`, integrate the last relevant `main` revision and pass release checks. Only an explicitly authorized release PR may bring `develop` into `main`.

## Compatibility policy

The compatibility baseline is [v1.0.0-rc.1](https://github.com/akea-dev/akealens/releases/tag/v1.0.0-rc.1), build 26Q4.1-rc.1, schema 27. Keep separate upgrade checks from RC1 and [v1.0.0](https://github.com/akea-dev/akealens/releases/tag/v1.0.0), build 26Q4.1, also schema 27. Include the previous stable release when it differs. See the [shared upgrade checks](.github/actions/check-upgrades/action.yml). Historical betas are outside the ongoing compatibility guarantee.

- Preserve installations, environment and saved settings, account access, API behavior, archive namespaces, media and recoverable work across updates. A missing sidecar, an older device protocol or an interrupted startup can occur on a supported installation.
- Keep the schema 20 bootstrap stable. Register each subsequent version in `MIGRATIONS` in `source/akealens/db.py` with a consecutive integer key starting at 21. Use the supplied connection and individual SQL statements. The runner owns the transaction and version row. Keep file operations outside that transaction.
- Test fresh setup, upgrading from the public baseline and the previous version, repeat startup, interruption and rollback. Check foreign keys and representative saved data. Run `tests/test_schema.py` through discovery and the container upgrade fixture in `tests/image/smoke.sh` with the earlier source directory.
- Obtain explicit approval before any incompatible or destructive change. Document backup, recovery and rollback in [UPDATE.md](UPDATE.md). Keep AMD64 and ARM64 coverage.

## Run tests

To match the [regression workflow](.github/workflows/image-smoke.yml), use Linux, Python 3.15 and FFmpeg (including ffprobe). Run these commands from the repository root in a dedicated development environment. Playwright may request permission to install system packages.

```sh
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install -c source/constraints.txt -r source/requirements.txt -r source/requirements-camera.txt playwright
python -m playwright install --with-deps chromium
python -m unittest discover -s tests
python tests/camera_wording.py
```

The [validation guide](docs/VALIDATION.md#automated-tests) covers additional browser scenarios. For recorder timing changes, see the [RTSP variable frame rate lab](.github/workflows/vfr-lab.yml). For documentation changes, check the affected links and examples.

## Document a feature

Start with the [guide index](docs/README.md) and the [source map](docs/ARCHITECTURE.md#where-to-start-in-the-code). Use the labels and defaults from the target branch. Show one task with a visible result, then link to troubleshooting or implementation details. Keep old heading links working when moving material. Verify the linked files and images on that branch.

For a screenshot, use the application with synthetic footage, fictional accounts and a clean browser profile. Identify the build and simulated data in the caption. Check the result on a phone and desktop. Link to the relevant section of the [screen tour](docs/TOUR.md). Keep earlier measurements with the revision, hardware, duration and workload that produced them.

## Open a pull request

Verify the base branch against the table above. Explain the problem, link any related issue, describe the change and list the checks you ran. Identify simulated scenarios, real hardware tests and anything still unverified. Mention any migration, restart or rollback steps.

The [image and regression workflow](.github/workflows/image-smoke.yml) checks pull requests on GitHub. The RTSP lab runs for relevant paths. Review failures and include enough detail for others to reproduce them safely.

Submit only material you have permission to contribute under [GPL-3.0-only](LICENSE). Preserve existing copyright and license notices. Identify the origin, version, license and modifications of any third-party material, and update the [third-party notices](THIRD_PARTY_NOTICES.md) where applicable.
