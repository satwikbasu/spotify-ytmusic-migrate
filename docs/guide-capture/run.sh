#!/bin/sh
# Regenerate the browser screenshots and clips for the guide.
#
#   docs/guide-capture/run.sh                 # all three browsers
#   docs/guide-capture/run.sh --browsers edge # one browser
#   docs/guide-capture/run.sh --raw-dir /work/docs/guide-capture/raw   # keep raw grabs
#
# Needs docker. The image has the vendors' own stable Chrome, Edge and Brave.
set -e
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
docker build -q -t ferry-guide-capture "$here" >/dev/null
docker run --rm --shm-size=1g -v "$repo:/work" -w /work \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    ferry-guide-capture python docs/guide-capture/capture_browsers.py "$@"
