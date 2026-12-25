#!/usr/bin/env bash
set -euo pipefail
for spec in "SMB2_02 SMB2_02 2.0.2" "SMB2_10 SMB2_10 2.1" "SMB3_00 SMB3_00 3.0" "SMB3_02 SMB3_02 3.0.2" "SMB3_11 SMB3_11 3.1.1" "SMB2_02 SMB3_11 3.1.1" "NT1 NT1 reject"; do
    read -r low high expected <<< "$spec"
    bash tests/image/nas_smoke.sh "$low" "$high" "$expected"
done