#!/usr/bin/env bash
set -euo pipefail
tag=$(cat RELEASE_TAG)
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-beta\.[0-9]+)?$ ]]
[[ "$(cat VERSION)" == "${tag#v}" || "$tag" == "v$(cat VERSION)-beta.${tag##*.}" ]]
[[ "$(gh api repos/akea-dev/akealens/commits/main --jq .sha)" == "$GITHUB_SHA" ]]
# Require an actual release tag. A branch with the same name cannot authorize a push.
gh api "repos/akea-dev/akealens/git/ref/tags/$tag" --silent
[[ "$(gh api "repos/akea-dev/akealens/commits/refs%2Ftags%2F$tag" --jq .sha)" == "$GITHUB_SHA" ]]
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
    skopeo inspect --config "oci-archive:$arch.tar" | jq -e --arg tag "${tag#v}" --arg sha "$GITHUB_SHA" '
      .config.Labels["org.opencontainers.image.version"]==$tag and
      .config.Labels["org.opencontainers.image.revision"]==$sha' >/dev/null
done
actual=$(curl --proto '=https' --proto-redir '=https' -fsSL -- "$(jq -r .source <<< "$REVIEW")" | sha256sum)
[[ "${actual%% *}" == "$(jq -r .sha256 <<< "$REVIEW")" ]]
