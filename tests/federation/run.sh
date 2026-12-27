#!/bin/bash
set -eu
cd "$(dirname "$0")/../.."
export LAB_PARENT=$(readlink /proc/self/ns/net)
exec unshare -Urn bash -ec '
  ip link set lo up
  ip link add fed0 type dummy
  ip addr add 10.55.0.1/24 dev fed0
  ip link set fed0 up
  ip route add default dev fed0
  exec python -u tests/federation/media_lab.py "$@"
' federation "$@"
