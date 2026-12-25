#!/bin/bash
# A new, unprivileged namespace for each run. No external interfaces.
set -eu
cd "$(dirname "$0")/.."
export LIVE_PARENT_NET=$(readlink /proc/self/ns/net)
exec unshare -Urn bash -ec '
  ip link set lo up
  ip link add lab0 type dummy
  ip addr add 10.55.0.1/24 dev lab0
  ip link set lab0 up
  ip route add default dev lab0
  exec python -u tests/live_sources.py "$@"
' live-lab "$@"
