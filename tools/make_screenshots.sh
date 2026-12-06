#!/usr/bin/env bash
# Rebuilds docs/images/*.webp from the two demo videos (download them from the
# v1.0-techfest release). Usage:
#   tools/make_screenshots.sh calyx-walkthrough-voiceover.mp4 calyx-latency-demo.mp4
# Private details (phone numbers, names, GPS coordinates, map) are pixelated and
# blurred heavily so they cannot be read back.
set -euo pipefail
WALK="$1"   # Techfest build, 3840x2160
LAT="$2"    # later chat UI build, 3840x2160
OUT="$(dirname "$0")/../docs/images"
mkdir -p "$OUT"

# The app card sits in the middle of the 4K screen recording.
CARD="crop=1280:1680:1280:400,scale=640:-1:flags=lanczos"
app_shot() {  # time  name
  ffmpeg -v error -y -ss "$1" -i "$WALK" -frames:v 1 -vf "$CARD" \
    -c:v libwebp -quality 82 -compression_level 6 "$OUT/$2.webp"
}
app_shot 6  main-screen
app_shot 18 stealth-mode
app_shot 32 decoy-protocol
app_shot 83 covert-ops

# Heavy redaction for one box: pixelate to 1/40, then a wide Gaussian blur.
# redact <in-label> <x> <y> <w> <h> <out-label>
redact() {
  echo "[$1]split[$1a][$1b];[$1b]crop=$4:$5:$2:$3,scale=iw/40:ih/40:flags=area,scale=$4:$5:flags=neighbor,gblur=sigma=25[$1p];[$1a][$1p]overlay=$2:$3[$6]"
}

# Incoming Guardian Relay call (phone mirror). Blur the caller's number line.
ffmpeg -v error -y -ss 85 -i "$WALK" -frames:v 1 -filter_complex \
  "[0]crop=1120:2160:1360:0[c0];$(redact c0 30 555 530 70 c1);[c1]scale=520:-1:flags=lanczos" \
  -c:v libwebp -quality 82 -compression_level 6 "$OUT/incoming-call.webp"

# Emergency SMS. Blur: sender number, coordinates card, both names, the Maps
# link with coordinates, and the map tile with its street name and pin.
ffmpeg -v error -y -ss 125 -i "$LAT" -frames:v 1 -filter_complex \
  "[0]crop=1030:2160:1408:0[s0];\
$(redact s0 260 70 300 100 s1);\
$(redact s1 20 200 790 210 s2);\
$(redact s2 118 440 132 70 s3);\
$(redact s3 60 630 126 85 s4);\
$(redact s4 60 765 126 85 s5);\
$(redact s5 50 1095 740 150 s6);\
$(redact s6 20 1440 790 495 s7);\
[s7]scale=520:-1:flags=lanczos" \
  -c:v libwebp -quality 82 -compression_level 6 "$OUT/emergency-sms.webp"

ls -la "$OUT"
