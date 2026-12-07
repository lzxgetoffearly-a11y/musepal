#!/bin/zsh
# Download the newest song made by the board (mp3, full quality) to Desktop/MusePal歌曲 and play it.
set -e
ROOT=${0:A:h:h:h}
T=$(sed -n 's/^#define DEVICE_TOKEN *"\(.*\)"/\1/p' $ROOT/firmware/include/secrets.h)
API=$(sed -n 's/^#define API_BASE *"\(.*\)"/\1/p' $ROOT/firmware/include/secrets.h)
DEV=${1:-musepal-001}
SID=$(curl -s -H "X-Device-Token: $T" "$API/v1/songs?device_id=$DEV" | python3 -c "import sys,json;i=json.load(sys.stdin)['items'];print(i[0]['song_id'] if i else '')")
[ -z "$SID" ] && { echo "no songs yet for $DEV"; exit 1; }
OUT=~/Desktop/MusePal歌曲; mkdir -p $OUT
curl -s -H "X-Device-Token: $T" -o "$OUT/$SID.mp3" "$API/v1/songs/$SID/audio?format=mp3"
echo "saved $OUT/$SID.mp3"; open "$OUT/$SID.mp3"
