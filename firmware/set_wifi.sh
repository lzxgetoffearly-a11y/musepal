#!/bin/zsh
# Saves the board's Wi-Fi name and password into include/secrets.h (never committed).
cd "$(dirname "$0")/include" || exit 1
read "S?Wi-Fi name (2.4 GHz): "
read -rs "P?Wi-Fi password (hidden): "; echo
S_ESC=${S//|/\\|}; P_ESC=${P//|/\\|}
sed -i '' "s|^#define WIFI_SSID .*|#define WIFI_SSID     \"$S_ESC\"|; s|^#define WIFI_PASS .*|#define WIFI_PASS     \"$P_ESC\"|" secrets.h
unset P P_ESC
echo "Saved. Tell Claude: done"
