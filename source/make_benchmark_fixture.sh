#!/bin/sh
# Build-time only. Original synthetic video and a mono test tone.
set -eu
ffmpeg -nostdin -hide_banner -loglevel error -y \
  -f lavfi -i testsrc2=size=${2:-1920x1080}:rate=20:duration=4 \
  -f lavfi -i sine=frequency=440:sample_rate=16000:duration=4 \
  -c:v libx264 -threads 2 -preset veryfast -profile:v high -pix_fmt yuv420p \
  -g 40 -bf 0 -keyint_min 40 -sc_threshold 0 -b:v "${3:-2400k}" -minrate "${3:-2400k}" -maxrate "${3:-2400k}" \
  -bufsize "${3:-2400k}" -x264-params nal-hrd=cbr -c:a aac -b:a 48k -ac 1 -movflags +faststart "$1"
