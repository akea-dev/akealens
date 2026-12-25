# Image distribution review

Beta 8 remains a candidate. The ordinary PR workflow builds and tests native OCI archives and publishes reports only. It cannot push to GHCR. No runtime downloads were added.

## Read the two native reports

Use the evidence-X64 and evidence-ARM64 artifacts from the same run. Each contains the manifest and digest, an SPDX SBOM, Debian binary and source versions, both Python inventories, Go module checksums, FFmpeg configuration, notices, source review list and risk report. A clean test run alone does not establish permission to distribute.

The automatic checks reject missing scans or assets, reported secrets, critical license findings, vulnerabilities listed in the [CISA Known Exploited Vulnerabilities catalog](https://www.cisa.gov/known-exploited-vulnerabilities-catalog) and critical vulnerabilities with a listed fix. Other high and critical findings require review of exposure, vendor status and remediation before promotion. Compare risk.json across builds. A missing fix or an absent catalog entry does not establish safety. Withhold approval for unresolved material risks.

The first patched beta 8 build on both architectures reported 95 high and three critical package findings across 49 distinct IDs. Two critical reports concern TLS in the mbedtls source package. The Debian installation contains libmbedcrypto16, and the TLS implementation needs separate applicability assessment. FFmpeg and ffprobe load libxml2. Treat XML processing as an open review item. Check the embedded Go runtime and x/net separately from Debian updates. See Debian's [first TLS entry](https://security-tracker.debian.org/tracker/CVE-2026-115490), [second TLS entry](https://security-tracker.debian.org/tracker/CVE-2026-116375) and [XML entry](https://security-tracker.debian.org/tracker/CVE-2026-6653). Recheck every candidate.

## Licenses and sources

Keep the [project license](../LICENSE) and [third-party notices](../THIRD_PARTY_NOTICES.md) together with each build. Preserve copyright and license text for MIT and BSD material and applicable Apache 2.0 notices. Keep source and modification notices for adapted code. Record changes to third-party components and review changes to linked libraries.

| Component | Candidate evidence and review |
|---|---|
| Akealens | GPL-3.0-only. Supply the exact repository archive including build and installation scripts. Keep the adapted MIT camera and UI notices. |
| Debian and Python | Retain /usr/share/doc, /usr/share/common-licenses, the CPython license and wheel metadata. Match source versions including Debian revisions and patches. Review wheel-bundled libraries and unknown license expressions. Python-kasa 0.10.2 is GPL-3.0-or-later, certifi is MPL-2.0. |
| FFmpeg and codecs | Debian FFmpeg 7.1.6-0+deb13u1 reports GPL-2.0-or-later, --enable-gpl, libx264 and libx265. Retain the exact sources, packaging, enabled library sources where required and LGPL relinking rights. The programs run separately. Check [FFmpeg licensing](https://ffmpeg.org/legal.html) and assess codec patents separately for the intended distribution. No patent clearance is claimed. |
| go2rtc | Copy only the upstream executable from the pinned image. Retain its MIT notice. The build verifies the revision and module sums and collects notices for embedded modules. Review Paho's EPL/EDL options, Apache NOTICE files and Go runtime terms. |
| Web assets | Keep the HLS.js 1.6.19 Apache 2.0 license, embedded credits, Material Icons license and browser notices. |
| Optional services | coturn and the reverse proxy use separate images. They are outside the Akealens image. |

Use the offline source list to group binaries by exact source version. Copyleft and unknown declarations are review hints. Scanner results can include licenses of files omitted from a binary. Review changed groups and exceptions against the retained notices. Include separately copied executables, vendored code and non-package assets in the review.

```sh
python3 tests/image/sources.py evidence-X64 evidence-ARM64 > source-review.tsv
```

Only explicitly selected names are fetched. For example, run the following from the exact clean release checkout to assemble **part** of a source bundle.

```sh
python3 tests/image/sources.py evidence-X64 evidence-ARM64 \
  --fetch ffmpeg x264 x265 python-kasa certifi --output selected-sources
```

The helper checks Debian .dsc component hashes and PyPI sdist hashes. Verify provenance, patches, wheel correspondence, completeness and build instructions before distribution. Add any other required sources. Provide the reviewed bundle with checksums and durable public access alongside the image, including a direct link in the package description and release notes. Verify anonymous retrieval and maintain availability. A general upstream URL or a list of package names alone is insufficient.

## Promotion after maintainer authorization

1. Require passing regression, browser, native, upgrade and RTSP checks on main. Review the candidates with the maintainer before tagging or publishing. Keep beta.7 as the upgrade fixture for beta.8.
2. Before enabling publication configure a random repository CANDIDATE_KEY for archive encryption and a protected ghcr-production environment with a required reviewer. Keep DISTRIBUTION_REVIEW environment-scoped. Without these credentials the workflow cannot promote an image.
3. After explicit authorization, tag the approved main commit with RELEASE_TAG and manually dispatch Publish reviewed images on main. Inspect the exact native artifacts before allowing the protected job to proceed. A new build requires a new review.
4. Set DISTRIBUTION_REVIEW as JSON with commit and run strings, X64 and ARM64 manifest digests including sha256 prefixes, risk.X64 and risk.ARM64 equal to the respective risk.json SHA-256 hex hashes, source equal to the public bundle HTTPS URL and sha256 equal to its hex digest. Set approved, security_reviewed and distribution_reviewed to true only after those checks pass. Refuse promotion if evidence is missing.
5. The job checks the receipt, tag, archive digests and source download, then promotes those archives without rebuilding. Reserve the version namespace for this workflow. An existing version or ambiguous registry response stops promotion. Beta builds update beta only. Stable builds update latest only.
6. Check package visibility and both anonymous install and upgrade jobs before publishing the GitHub release. Include the exact digests, SBOMs, source link and [installation guide](IMAGES.md). Retain reports outside temporary Actions storage. A failed post-push check requires intervention.
