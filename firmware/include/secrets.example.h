// Copy this file to secrets.h and fill it in. secrets.h is in .gitignore: never commit it.
#pragma once
#define WIFI_SSID     "your-wifi-name"
#define WIFI_PASS     "your-wifi-password"
#define API_BASE      "http://192.168.x.x:8000"   // local mock server, or http://<elastic-ip> / https://<your-domain>
#define DEVICE_ID     "musepal-001"
#define DEVICE_TOKEN  ""                          // must match MUSEPAL_DEVICE_TOKEN on the server
#define WIFI_FALLBACK_SSID ""                     // optional open network (no password) tried if the main Wi-Fi fails
