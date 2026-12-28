#!/usr/bin/env bash
set -euo pipefail
repo=akea-dev/akealens
image=ghcr.io/$repo
channel=$(python3 tests/image/release.py --channel)
tag=$(cat RELEASE_TAG)
if [[ "${1:-}" == --dry-run ]]; then
    printf '%s %s\n' "$image:$tag" "$image:$channel"
    exit 0
fi
[[ $# == 0 ]]
echo "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
trap 'docker logout ghcr.io >/dev/null' EXIT
token=$(curl -fsS -u "$GITHUB_ACTOR:$GH_TOKEN" "https://ghcr.io/token?service=ghcr.io&scope=repository:$repo:pull,push" | jq -er .token)
ensure_unused() {
    local status
    status=$(curl -sS -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $token" \
      -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json' \
      "https://ghcr.io/v2/$repo/manifests/$tag")
    [[ "$status" == 404 ]] || { echo "Version exists or registry unavailable ($status)"; exit 1; }
}
ensure_unused
refs=()
for arch in X64 ARM64; do
    digest=$(cat "artifacts/evidence-$arch/digest")
    skopeo copy --preserve-digests "oci-archive:$arch.tar" "docker://$image@$digest"
    refs+=("$image@$digest")
done
ensure_unused
docker buildx imagetools create -t "$image:$tag" "${refs[@]}"
docker buildx imagetools inspect --raw "$image:$tag" > index.json
jq -e --arg x "${refs[0]##*@}" --arg a "${refs[1]##*@}" '
  (.manifests | length)==2 and
  any(.manifests[]; .platform.os=="linux" and .platform.architecture=="amd64" and .digest==$x) and
  any(.manifests[]; .platform.os=="linux" and .platform.architecture=="arm64" and .digest==$a)
' index.json
docker buildx imagetools create -t "$image:$channel" "$image:$tag"
docker buildx imagetools inspect --raw "$image:$channel" | cmp index.json -
