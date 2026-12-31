# Image distribution review

The first stable release [v1.0.0](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) lists the GHCR image digests for Linux AMD64 and ARM64 and links to the corresponding source archive. See the [installation guide](IMAGES.md) for Docker Compose templates.

## Weekly maintenance

The **Weekly component review** workflow lists differences for Python, HLS.js, go2rtc, coturn and the Traefik test image. Review its summary before releases. Dependabot checks the Dockerfile and action pins. These checks never run on the recorder. Review compatibility and update integrity hashes, notices and image inventories together. Native image reports include Python, Expat, SQLite and Go versions. Compare the full risk reports as well as the high and critical ID changes since Beta 10. Refresh Debian packages by rebuilding and testing both architectures.

## Publication workflow

The pull request workflow builds and tests native OCI archives and publishes reports only. It cannot push to GHCR.

Run these checks from the repository root before tagging. They require no registry access.

```sh
python3 tests/image/release.py
bash tests/image/publish.sh --dry-run
python3 -m unittest discover -s tests -p test_release.py
```

The plan checks RELEASE_TAG, VERSION, BUILD, application metadata and the Dockerfile label. Candidate numbers are positive decimal integers without leading zeros. Keep the suffix on the build and image version and the base version in VERSION. For example, RC1 uses `v1.0.0-rc.1`, `26Q4.1-rc.1` and `1.0.0`. Record the public index digest of each unrelated channel or its confirmed absence before promotion. Compare them again afterwards. Verify both the version and selected channel against the reviewed Linux manifests and verify the public release type and tag commit.

## Read the two native reports

Use the evidence-X64 and evidence-ARM64 artifacts from the same run. Each contains the manifest and digest, an SPDX SBOM, Debian binary and source versions, both Python inventories, Go module checksums, FFmpeg configuration, notices, source review list and risk report. A clean test run alone does not establish permission to distribute.

The automatic checks reject missing scans or assets, reported secrets, critical license findings, vulnerabilities listed in the [CISA Known Exploited Vulnerabilities catalog](https://www.cisa.gov/known-exploited-vulnerabilities-catalog) and critical vulnerabilities with a listed fix. Other high and critical findings require review of exposure, vendor status and remediation before promotion. Compare risk.json across builds. A missing fix or an absent catalog entry does not establish safety. Withhold approval for unresolved material risks.

### Historical example from Beta 8

These findings describe the named build. For release decisions use the two reports from the actual candidate.

The first patched beta 8 build on both architectures reported 95 high and three critical package findings across 49 distinct IDs. Two critical reports concern TLS in the mbedtls source package. The Debian installation contains libmbedcrypto16, and the TLS implementation needs separate applicability assessment. FFmpeg and ffprobe load libxml2. Treat XML processing as an open review item. Check the embedded Go runtime and x/net separately from Debian updates. See Debian's [first TLS entry](https://security-tracker.debian.org/tracker/CVE-2026-115490), [second TLS entry](https://security-tracker.debian.org/tracker/CVE-2026-116375) and [XML entry](https://security-tracker.debian.org/tracker/CVE-2026-6653). Recheck every candidate.

For beta 8 the intended deployment is a trusted camera network with an HTTPS proxy. Keep go2rtc management and RTSP on loopback. Restrict the callback and WebRTC ports to intended peers. The motion receiver limits payloads and rejects DTDs. These controls reduce exposure without proving that all findings are unreachable. Retest the next go2rtc update with WebRTC, audio and recording before adoption. Track the embedded Go runtime and x/net separately. Keep unresolved findings visible to the maintainer.

## Licenses and sources

Keep the [project license](../LICENSE) and [third-party notices](../THIRD_PARTY_NOTICES.md) together with each build. Preserve copyright and license text for MIT and BSD material and applicable Apache 2.0 notices. Keep source and modification notices for adapted code. Record changes to third-party components and review changes to linked libraries.

| Component | Candidate evidence and review |
|---|---|
| Akealens | GPL-3.0-only. Supply the exact repository archive including build and installation scripts. Keep the adapted MIT camera and UI notices. |
| Debian and Python | Retain /usr/share/doc, /usr/share/common-licenses, the CPython license and wheel metadata. Match source versions including Debian revisions and patches. Review wheel-bundled libraries and unknown license expressions. Python-kasa 0.13.0 is GPL-3.0-or-later, certifi is MPL-2.0. |
| FFmpeg and codecs | Debian FFmpeg 7.1.6-0+deb13u1 reports GPL-2.0-or-later, --enable-gpl, libx264 and libx265. Retain the exact sources, packaging, enabled library sources where required and LGPL relinking rights. The programs run separately. Check [FFmpeg licensing](https://ffmpeg.org/legal.html) and assess codec patents separately for the intended distribution. No patent clearance is claimed. |
| go2rtc | Copy only the upstream executable from the pinned image. Retain its MIT notice. The build verifies the revision and module sums and collects notices for embedded modules. Review Paho's EPL/EDL options, Apache NOTICE files and Go runtime terms. |
| Web assets | Keep the HLS.js 1.7.5 Apache 2.0 license, embedded credits, Material Icons license and browser notices. |
| Optional services | coturn and the reverse proxy use separate images. They are outside the Akealens image. |

Edit the root notice, then run `python3 tests/image/notices.py --write` to regenerate the packaged copy. Run the command without arguments to check both copies. The image audit checks every relative destination again inside the container. The build recipe belongs to the repository outside the image build context, so its packaged link opens the project repository. For the exact recipe use the matching source archive.

## Prepare the source archive locally

From a clean checkout of the exact candidate commit, download both reports from the same successful run. Use Python 3, the GitHub CLI, Git and Docker on Linux. The [test environment](../CONTRIBUTING.md#run-tests) tracks the regression job. No registry login or deployment is needed.

```sh
gh run download "$RUN_ID" -p 'evidence-*' -D .release-evidence/current
python3 tests/image/bundle.py .release-evidence/current/evidence-* \
  --output .release-evidence/akealens-sources
(cd .release-evidence/akealens-sources && sha256sum --check SHA256SUMS)
```

This creates a single local tar file. It includes the Git archive, both manifests and SBOMs, a versioned Debian source index, original sources and packaging for packages flagged by the license inventory or Debian notices, the copyleft Python source distributions and the Paho module verified against the embedded Go checksum. The helper verifies downloads against APT's signed indexes, falling back to Debian Snapshot with .dsc checks for retired versions. To reuse downloads from a previous build add `--reuse PATH` pointing to the previous extracted directory. File hashes are checked again.

Review changed or unknown terms and separately downloaded components against the notices. The list is conservative and can include licenses of unused files. Use `tests/image/sources.py` for offline triage or targeted follow-up. Ensure wheel and vendored code correspondence before approval. For a release build, regenerate the tar from that run's reports and verify the manifest digests. After authorization, make the archive and checksum freely downloadable alongside the images and link them directly from the package description and release notes. Retain them for recipients.

## Promotion after maintainer authorization

1. Require passing regression, browser, native, upgrade and RTSP checks on main. Review the candidates with the maintainer before tagging or publishing. Both native builds and both anonymous installation jobs run a fresh install and the [same upgrade checks](../.github/actions/check-upgrades/action.yml). Keep RC1 and 1.0.0 pinned separately. Before the next release, add the previous stable version if distinct, using its full tag commit, a separate checkout path and a matching tag check. Run each distinct upgrade once per image.
2. Before enabling publication configure a random repository CANDIDATE_KEY for archive encryption and a protected ghcr-production environment with a required reviewer. Keep DISTRIBUTION_REVIEW environment-scoped. Without these credentials the workflow cannot promote an image.
3. After explicit authorization, tag the approved main commit with RELEASE_TAG and manually dispatch Publish reviewed images on main. Inspect the exact native artifacts before allowing the protected job to proceed. A new build requires a new review.
4. After release authorization, make the verified source archive and checksums publicly downloadable before approving the protected job. Mark image verification as pending on the release page. Match the prerelease flag to the release plan. Set DISTRIBUTION_REVIEW as JSON with commit and run strings, X64 and ARM64 manifest digests including sha256 prefixes, risk.X64 and risk.ARM64 equal to the respective risk.json SHA-256 hex hashes, source equal to the public bundle HTTPS URL and sha256 equal to its hex digest. Set approved, security_reviewed and distribution_reviewed to true only after those checks pass. Refuse promotion if evidence is missing.
5. The job checks the receipt, tag, archive digests and source download, then promotes those archives without rebuilding. Reserve the version namespace for this workflow. An existing version or ambiguous registry response stops promotion. Beta builds update only `beta`, release candidates only `rc` and stable builds only `latest`. The GitHub release must be marked as a prerelease for beta and RC tags.
6. Check package visibility and both anonymous install and upgrade jobs before finalizing the GitHub release notes. Include the exact digests, SBOMs, source link and [installation guide](IMAGES.md). Retain reports outside temporary Actions storage. A failed post-push check requires intervention.
