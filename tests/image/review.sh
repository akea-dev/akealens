#!/usr/bin/env bash
set -euo pipefail
python3 tests/image/release.py
tag=$(cat RELEASE_TAG)
[[ "$(gh api repos/akea-dev/akealens/commits/main --jq .sha)" == "$GITHUB_SHA" ]]
# Require an actual release tag. A branch with the same name cannot authorize a push.
gh api "repos/akea-dev/akealens/git/ref/tags/$tag" --silent
[[ "$(gh api "repos/akea-dev/akealens/commits/refs%2Ftags%2F$tag" --jq .sha)" == "$GITHUB_SHA" ]]
# The public source bundle is already attached to the pending release.
expected=$(python3 tests/image/release.py --github-type)
[[ "$(gh api "repos/akea-dev/akealens/releases/tags/$tag" --jq '.prerelease | tostring')" == "$expected" ]]
test -n "$KEY"
# A protected environment reviewer supplies a receipt bound to this exact run.
jq -e --arg commit "$GITHUB_SHA" --arg run "$GITHUB_RUN_ID" '
  .commit==$commit and .run==$run and .approved==true and
  .security_reviewed==true and .distribution_reviewed==true and
  (.source | startswith("https://")) and (.sha256 | test("^[a-f0-9]{64}$"))
' <<< "$REVIEW" >/dev/null
for arch in X64 ARM64; do
    report="artifacts/evidence-$arch/risk.json"
    jq -e '.blockers == {}' "$report" >/dev/null
    risk=$(sha256sum "$report")
    [[ "${risk%% *}" == "$(jq -er --arg arch "$arch" '.risk[$arch]' <<< "$REVIEW")" ]]
    digest=$(cat "artifacts/evidence-$arch/digest")
    [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
    [[ "$digest" == "$(jq -r --arg arch "$arch" '.[$arch]' <<< "$REVIEW")" ]]
    gpg --batch --pinentry-mode loopback --passphrase-fd 0 -o "$arch.tar" \
        --decrypt "artifacts/sealed-$arch/candidate.tar.gpg" <<< "$KEY"
    actual=$(skopeo inspect --raw "oci-archive:$arch.tar" | sha256sum)
    [[ "$digest" == "sha256:${actual%% *}" ]]
    platform=amd64
    if [[ "$arch" == ARM64 ]]; then platform=arm64; fi
    skopeo inspect --config "oci-archive:$arch.tar" | jq -e --arg platform "$platform" --arg tag "${tag#v}" --arg sha "$GITHUB_SHA" '
      .os=="linux" and .architecture==$platform and
      .config.Labels["org.opencontainers.image.version"]==$tag and
      .config.Labels["org.opencontainers.image.revision"]==$sha' >/dev/null
done
actual=$(curl --proto '=https' --proto-redir '=https' -fsSL -- "$(jq -r .source <<< "$REVIEW")" | sha256sum)
[[ "${actual%% *}" == "$(jq -r .sha256 <<< "$REVIEW")" ]]
