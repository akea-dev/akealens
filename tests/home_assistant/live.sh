#!/bin/bash
# Run the HA, gateway and browser fixture without access to LAN interfaces or the Internet.
set -eu
cd "$(dirname "$0")/../.."
export LAB_PARENT=$(readlink /proc/self/ns/net)
exec unshare -Urn bash -ec '
  ip link set lo up
  ip link add lab0 type dummy
  ip addr add 10.55.0.1/24 dev lab0
  ip link set lab0 up
  exec python -u tests/home_assistant/live.py
'
