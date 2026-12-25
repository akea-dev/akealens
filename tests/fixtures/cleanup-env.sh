#!/bin/bash
# Run in the deployment directory. Removes retired settings only; preserves all values and comments otherwise.
set -euo pipefail
file=${1:-akealens.env}
[[ -f "$file" && ! -L "$file" ]] || { echo 'ENV file missing or is a symlink' >&2; exit 1; }
umask 077
backup=$(mktemp "${file}.before-cleanup.XXXXXX")
cp -- "$file" "$backup"
chmod 600 "$backup"
tmp=$(mktemp "${file}.cleanup.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
# Do not print lines: this file contains credentials. Keep all unrecognised keys unchanged.
awk '!/^[[:space:]]*(export[[:space:]]+)?(STORAGE|STORAGE_ALLOWED|ALLOW_OWN_STORAGE|LOCAL_ROOT|LOCAL_LOGIN|UPLOAD_AT|MOTION_EXTEND_WITHIN|MAX_CAMERAS_PER_USER|MULTIUSER)[[:space:]]*=/' "$file" > "$tmp"
# Refuse malformed/missing critical infrastructure values instead of replacing the file.
for key in SECRET_KEY ENCRYPTION_KEY DATA_DIR; do
  grep -Eq "^[[:space:]]*(export[[:space:]]+)?${key}[[:space:]]*=[[:space:]]*[^[:space:]]" "$tmp" || { echo "Required variable missing: $key" >&2; exit 1; }
done
chmod 600 "$tmp"
chown --reference="$file" "$tmp"
mv -- "$tmp" "$file"
echo "Retired variables removed. Backup: $backup"
