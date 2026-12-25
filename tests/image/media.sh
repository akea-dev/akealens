#!/bin/sh
set -eu
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
ff() { ffmpeg -nostdin -hide_banner -loglevel error "$@"; }
ff -f lavfi -i testsrc2=size=128x96:rate=15 -f lavfi -i sine=sample_rate=16000 \
    -t 2 -vf fps=15 -c:v libx264 -threads:v 1 -g 15 -c:a aac \
    -f segment -segment_time 1 -reset_timestamps 1 -segment_format mp4 \
    -segment_format_options movflags=+frag_keyframe+empty_moov+default_base_moof seg%d.mp4
printf "file 'seg0.mp4'\nfile 'seg1.mp4'\n" > files
ff -f concat -safe 1 -i files -c copy joined.mp4
ff -i joined.mp4 -c copy -f hls -hls_time 1 index.m3u8
test "$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of csv=p=0 joined.mp4)" = h264
test "$(ffprobe -v error -select_streams a:0 -show_entries stream=codec_name -of csv=p=0 joined.mp4)" = aac
ff -i index.m3u8 -map 0:a -c:a libopus audio.ogg
ff -i audio.ogg -f null -
ff -i index.m3u8 -map 0:v -f null -
ffmpeg -hide_banner -demuxers | grep -w rtsp
