#!/bin/sh
# Turn a screen recording into the guide's small silent clip:
# NAME.webm (VP9), NAME.mp4 (H.264) and NAME.poster.jpg (last frame).
#
#   docs/guide-capture/encode_clip.sh [--speed 1.5] [--width 1280] recording.mp4 NAME
#
# Output goes to docs/site/assets/guide/. Aim for 5 to 15 seconds and under 1 MB.
set -e
speed=1
width=1280
while [ $# -gt 2 ]; do
  case "$1" in
    --speed) speed=$2; shift 2 ;;
    --width) width=$2; shift 2 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
[ $# -eq 2 ] || { echo "usage: $0 [--speed N] [--width W] recording NAME" >&2; exit 2; }
src=$1
here=$(cd "$(dirname "$0")" && pwd)
out="$here/../site/assets/guide/$2"
vf="setpts=PTS/$speed,tpad=stop_mode=clone:stop_duration=1.2,scale=$width:-2:flags=lanczos,format=yuv420p"

ffmpeg -loglevel error -y -i "$src" -an -vf "$vf" -r 30 \
  -c:v libvpx-vp9 -b:v 0 -crf 42 -row-mt 1 -deadline good -cpu-used 2 "$out.webm"
ffmpeg -loglevel error -y -i "$src" -an -vf "$vf" -r 30 \
  -c:v libx264 -preset veryslow -crf 30 -tune stillimage -movflags +faststart "$out.mp4"
ffmpeg -loglevel error -y -sseof -0.6 -i "$out.mp4" -frames:v 1 -update 1 -q:v 4 "$out.poster.jpg"
ls -lh "$out.webm" "$out.mp4" "$out.poster.jpg"
