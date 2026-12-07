// MusePal device firmware v0.1
//
//   hold the knob  -> record a hum (red keys, max 12 s)
//   let go         -> upload to the server (yellow), poll until the song is ready
//   song ready     -> stream it to the speaker (green)
//   turn the knob  -> volume (any time)
//
// Server API: docs/API.md. Settings: include/secrets.h (copy from secrets.example.h).

#include <Arduino.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <driver/i2s.h>
#include <Adafruit_NeoTrellis.h>
#include <Adafruit_seesaw.h>
#include "pins.h"
#include "secrets.h"
#include <PubSubClient.h>
#if __has_include("certs.h")
#include "certs.h"
#define HAVE_IOT 1
#endif

#define FW_VERSION "0.2.0"

static const i2s_port_t I2S_SPK = I2S_NUM_0;
static const i2s_port_t I2S_MIC = I2S_NUM_1;
static const int MAX_REC_S = 12;
static const int MIN_REC_MS = 1500;

Adafruit_NeoTrellis trellis;
Adafruit_seesaw encoder;
static bool g_trellisOk = false, g_encoderOk = false;
static int g_volume = 60;           // 0..100
static int32_t g_encLast = 0;

// ---------------------------------------------------------------- LEDs
static uint32_t rgb(uint8_t r, uint8_t g, uint8_t b) { return ((uint32_t)r << 16) | ((uint32_t)g << 8) | b; }
static void fill(uint32_t c) {
  if (!g_trellisOk) return;
  for (int i = 0; i < 16; i++) trellis.pixels.setPixelColor(i, c);
  trellis.pixels.show();
}
static void spinner(uint32_t c, uint32_t t) {  // one lit key walking around the edge
  if (!g_trellisOk) return;
  static const uint8_t ring[12] = {0, 1, 2, 3, 7, 11, 15, 14, 13, 12, 8, 4};
  int k = (t / 120) % 12;
  for (int i = 0; i < 16; i++) trellis.pixels.setPixelColor(i, 0);
  trellis.pixels.setPixelColor(ring[k], c);
  trellis.pixels.setPixelColor(ring[(k + 11) % 12], (c >> 2) & 0x3F3F3F);
  trellis.pixels.show();
}
static void levelBar(float level01, uint32_t c) {  // recording meter: rows light up with loudness
  if (!g_trellisOk) return;
  int n = constrain((int)(level01 * 16), 1, 16);
  // whole pad stays dim red while recording, so it's obvious; louder = more bright keys
  for (int i = 0; i < 16; i++) trellis.pixels.setPixelColor(i, i < n ? c : (c >> 3) & 0x1F1F1F);
  trellis.pixels.show();
}
static const uint32_t IDLE = 0x000010, REC = 0xA00000, WAIT = 0x302000, PLAY = 0x003000, ERR = 0x400000;

// ---------------------------------------------------------------- audio
static bool i2sInit() {
  i2s_config_t spk = {};
  spk.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
  spk.sample_rate = SAMPLE_RATE;
  spk.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
  spk.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  spk.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  spk.dma_buf_count = 8;
  spk.dma_buf_len = 512;
  spk.tx_desc_auto_clear = true;
  i2s_pin_config_t sp = {};
  sp.mck_io_num = I2S_PIN_NO_CHANGE;
  sp.bck_io_num = PIN_AMP_BCLK;
  sp.ws_io_num = PIN_AMP_WS;
  sp.data_out_num = PIN_AMP_DATA;
  sp.data_in_num = I2S_PIN_NO_CHANGE;

  i2s_config_t mic = {};
  mic.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
  mic.sample_rate = SAMPLE_RATE;
  mic.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
  mic.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  mic.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  mic.dma_buf_count = 8;
  mic.dma_buf_len = 256;
  i2s_pin_config_t mp = {};
  mp.mck_io_num = I2S_PIN_NO_CHANGE;
  mp.bck_io_num = PIN_MIC_BCLK;
  mp.ws_io_num = PIN_MIC_WS;
  mp.data_out_num = I2S_PIN_NO_CHANGE;
  mp.data_in_num = PIN_MIC_DATA;

  if (i2s_driver_install(I2S_SPK, &spk, 0, NULL) != ESP_OK) return false;
  if (i2s_set_pin(I2S_SPK, &sp) != ESP_OK) return false;
  if (i2s_driver_install(I2S_MIC, &mic, 0, NULL) != ESP_OK) return false;
  if (i2s_set_pin(I2S_MIC, &mp) != ESP_OK) return false;
  i2s_zero_dma_buffer(I2S_SPK);
  return true;
}

static void beep(float freq, int ms) {
  const int frames = 256;
  int16_t buf[frames * 2];
  float ph = 0, step = 2.0f * PI * freq / SAMPLE_RATE;
  int16_t amp = 40 * g_volume;  // gentle
  for (int done = 0; done < SAMPLE_RATE * ms / 1000; done += frames) {
    for (int i = 0; i < frames; i++) {
      int16_t s = (int16_t)(amp * sinf(ph));
      ph += step;
      if (ph > 2 * PI) ph -= 2 * PI;
      buf[2 * i] = buf[2 * i + 1] = s;
    }
    size_t w;
    i2s_write(I2S_SPK, buf, sizeof(buf), &w, portMAX_DELAY);
  }
  i2s_zero_dma_buffer(I2S_SPK);
}
static void beepError() { beep(220, 250); beep(165, 400); }

// ---------------------------------------------------------------- input
static bool knobDown() { return g_encoderOk && !encoder.digitalRead(ENCODER_SWITCH_PIN); }

static void pollVolume() {
  if (!g_encoderOk) return;
  int32_t p = encoder.getEncoderPosition();
  if (p != g_encLast) {
    g_volume = constrain(g_volume + (g_encLast - p) * 5, 0, 100);  // clockwise = louder
    g_encLast = p;
    Serial.printf("volume %d\n", g_volume);
  }
}

// ---------------------------------------------------------------- record
// Returns a PSRAM buffer: 44-byte WAV header + 16-bit mono PCM. Caller frees.
static uint8_t *recordHum(size_t *outLen) {
  // Each SPH0645 slot is high-passed (~80 Hz) on its own; we keep the louder
  // mic, then normalise. Averaging the two let DC drift swamp a quiet hum.
  const size_t maxSamples = (size_t)SAMPLE_RATE * MAX_REC_S;
  uint8_t *wav = (uint8_t *)ps_malloc(44 + maxSamples * 2);
  int16_t *alt = (int16_t *)ps_malloc(maxSamples * 2);
  if (!wav || !alt) { free(wav); free(alt); return nullptr; }
  int16_t *pcm = (int16_t *)(wav + 44);
  int32_t raw[512];  // 256 stereo frames
  size_t n = 0, got;
  float lp[2] = {0, 0}, prev[2] = {0, 0}, hp[2] = {0, 0}, peak = 0;
  double energy[2] = {0, 0};
  const float a = 0.97f;  // one-pole high-pass, ~80 Hz at 16 kHz
  i2s_zero_dma_buffer(I2S_MIC);
  for (int i = 0; i < 12; i++) {  // ~200 ms: let the mics settle, prime the filters
    i2s_read(I2S_MIC, raw, sizeof(raw), &got, pdMS_TO_TICKS(100));
    for (int f = 0; f < (int)(got / 8); f++)
      for (int c = 0; c < 2; c++) { float s = raw[2 * f + c] >> 14; lp[c] += 0.01f * (s - lp[c]); prev[c] = s; }
  }
  uint32_t t0 = millis();
  while (knobDown() && n < maxSamples) {
    if (i2s_read(I2S_MIC, raw, sizeof(raw), &got, pdMS_TO_TICKS(200)) != ESP_OK || !got) break;
    int frames = got / 8;
    float blockPeak = 0;
    for (int i = 0; i < frames && n < maxSamples; i++) {
      int16_t out[2];
      for (int c = 0; c < 2; c++) {
        float s = raw[2 * i + c] >> 14;                 // 18-bit sample
        hp[c] = a * (hp[c] + s - prev[c]); prev[c] = s;  // high-pass
        float v = constrain(hp[c] * 2.0f, -32767.0f, 32767.0f);  // x8 vs plain 16-bit
        out[c] = (int16_t)v;
        energy[c] += v * v;
      }
      pcm[n] = out[0]; alt[n] = out[1]; n++;
      blockPeak = max(blockPeak, (float)max(abs(out[0]), abs(out[1])));
    }
    peak = 0.8f * peak + 0.2f * blockPeak;
    levelBar(min(1.0f, peak / 4000.0f), REC);
  }
  int use = energy[1] > energy[0] ? 1 : 0;
  if (use) memcpy(pcm, alt, n * 2);
  free(alt);
  int16_t pk = 1;
  for (size_t i = 0; i < n; i++) pk = max(pk, (int16_t)abs(pcm[i]));
  float g = min(16.0f, 29000.0f / pk);  // normalise, but don't blow up pure noise
  for (size_t i = 0; i < n; i++) pcm[i] = (int16_t)constrain(pcm[i] * g, -32767.0f, 32767.0f);
  Serial.printf("mic rms L=%.0f R=%.0f -> using %s, peak %d, gain %.1f\n",
                sqrt(energy[0] / max<size_t>(n, 1)), sqrt(energy[1] / max<size_t>(n, 1)),
                use ? "R" : "L", pk, g);
  uint32_t ms = millis() - t0;
  Serial.printf("recorded %u samples (%.1f s)\n", (unsigned)n, n / (float)SAMPLE_RATE);
  if (ms < MIN_REC_MS) { free(wav); return nullptr; }

  uint32_t dataLen = n * 2, rate = SAMPLE_RATE, byteRate = SAMPLE_RATE * 2;
  uint8_t *h = wav;
  memcpy(h, "RIFF", 4); uint32_t riff = 36 + dataLen; memcpy(h + 4, &riff, 4);
  memcpy(h + 8, "WAVEfmt ", 8);
  uint32_t fmtLen = 16; uint16_t pcmFmt = 1, ch = 1, align = 2, bits = 16;
  memcpy(h + 16, &fmtLen, 4); memcpy(h + 20, &pcmFmt, 2); memcpy(h + 22, &ch, 2);
  memcpy(h + 24, &rate, 4); memcpy(h + 28, &byteRate, 4); memcpy(h + 32, &align, 2); memcpy(h + 34, &bits, 2);
  memcpy(h + 36, "data", 4); memcpy(h + 40, &dataLen, 4);
  *outLen = 44 + dataLen;
  return wav;
}

// ---------------------------------------------------------------- HTTP
static bool isHttps() { return strncmp(API_BASE, "https", 5) == 0; }

static bool httpBegin(HTTPClient &http, WiFiClient &plain, WiFiClientSecure &tls, const String &path) {
  String url = String(API_BASE) + path;
  bool ok;
  if (isHttps()) {
    tls.setInsecure();  // TODO(v0.2): pin the Let's Encrypt root CA instead
    ok = http.begin(tls, url);
  } else {
    ok = http.begin(plain, url);
  }
  if (ok && strlen(DEVICE_TOKEN)) http.addHeader("X-Device-Token", DEVICE_TOKEN);
  http.setTimeout(20000);
  return ok;
}

static String jsonField(const String &body, const char *key) {  // tiny flat-JSON reader
  String k = String("\"") + key + "\":";
  int i = body.indexOf(k);
  if (i < 0) return "";
  i += k.length();
  while (i < (int)body.length() && body[i] == ' ') i++;
  if (body[i] == '"') {
    int j = body.indexOf('"', i + 1);
    return body.substring(i + 1, j);
  }
  int j = i;
  while (j < (int)body.length() && body[j] != ',' && body[j] != '}') j++;
  return body.substring(i, j);
}

static String uploadHum(const uint8_t *wav, size_t len) {
  const char *B = "----musepalBoundary7MA4YWxk";
  String pre = String("--") + B + "\r\nContent-Disposition: form-data; name=\"device_id\"\r\n\r\n" + DEVICE_ID +
               "\r\n--" + B + "\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"hum.wav\"\r\n" +
               "Content-Type: audio/wav\r\n\r\n";
  String post = String("\r\n--") + B + "--\r\n";
  size_t total = pre.length() + len + post.length();
  uint8_t *body = (uint8_t *)ps_malloc(total);
  if (!body) return "";
  memcpy(body, pre.c_str(), pre.length());
  memcpy(body + pre.length(), wav, len);
  memcpy(body + pre.length() + len, post.c_str(), post.length());

  HTTPClient http; WiFiClient plain; WiFiClientSecure tls;
  String jobId;
  if (httpBegin(http, plain, tls, "/v1/hums")) {
    http.addHeader("Content-Type", String("multipart/form-data; boundary=") + B);
    int code = http.POST(body, total);
    String resp = http.getString();
    Serial.printf("POST /v1/hums -> %d %s\n", code, resp.c_str());
    if (code == 202) jobId = jsonField(resp, "job_id");
    http.end();
  }
  free(body);
  return jobId;
}

// ---------------------------------------------------------------- MQTT (AWS IoT Core)
// The server pushes musepal/<id>/song_ready, job_failed and settings. HTTP polling stays as a slow fallback.
#ifdef HAVE_IOT
static WiFiClientSecure g_mqttTls;
static PubSubClient g_mqtt(g_mqttTls);
static uint32_t g_mqttRetryAt = 0;
#endif
static String g_readySong, g_readyJob, g_failedJob;

static void onMqtt(char *topic, byte *payload, unsigned len) {
  String body; body.reserve(len);
  for (unsigned i = 0; i < len; i++) body += (char)payload[i];
  String t(topic);
  Serial.printf("mqtt <- %s %s\n", topic, body.c_str());
  if (t.endsWith("/song_ready")) { g_readyJob = jsonField(body, "job_id"); g_readySong = jsonField(body, "song_id"); }
  else if (t.endsWith("/job_failed")) g_failedJob = jsonField(body, "job_id");
  else if (t.endsWith("/settings")) {
    String v = jsonField(body, "volume");
    if (v.length()) { g_volume = constrain(v.toInt(), 0, 100); Serial.printf("volume set from app: %d\n", g_volume); }
  }
}

static void mqttLoop() {
#ifdef HAVE_IOT
  if (WiFi.status() != WL_CONNECTED) return;
  if (g_mqtt.connected()) { g_mqtt.loop(); return; }
  if (millis() < g_mqttRetryAt) return;
  g_mqttRetryAt = millis() + 15000;
  static bool init = false;
  if (!init) {
    g_mqttTls.setCACert(AWS_ROOT_CA);
    g_mqttTls.setCertificate(DEVICE_CERT);
    g_mqttTls.setPrivateKey(DEVICE_KEY);
    g_mqtt.setServer(IOT_ENDPOINT, 8883);
    g_mqtt.setBufferSize(1024);
    g_mqtt.setKeepAlive(60);
    g_mqtt.setCallback(onMqtt);
    init = true;
  }
  IPAddress ip;
  if (!WiFi.hostByName(IOT_ENDPOINT, ip)) {  // campus DNS can lag on new names: fall back to public DNS
    WiFi.config(WiFi.localIP(), WiFi.gatewayIP(), WiFi.subnetMask(), IPAddress(8, 8, 8, 8), IPAddress(1, 1, 1, 1));
    Serial.println("mqtt: DNS failed, switched to 8.8.8.8");
  }
  uint32_t t0 = millis();
  if (g_mqtt.connect(DEVICE_ID)) {
    String base = String("musepal/") + DEVICE_ID + "/";
    g_mqtt.subscribe((base + "song_ready").c_str(), 1);
    g_mqtt.subscribe((base + "job_failed").c_str(), 1);
    g_mqtt.subscribe((base + "settings").c_str(), 1);
    Serial.printf("mqtt: connected to AWS IoT in %lu ms\n", millis() - t0);
  } else {
    Serial.printf("mqtt: connect failed, state %d (retry in 15 s)\n", g_mqtt.state());
  }
#endif
}

static bool mqttUp() {
#ifdef HAVE_IOT
  return g_mqtt.connected();
#else
  return false;
#endif
}

// Waits for the song: MQTT push (instant) or, as a fallback, an HTTP poll (every 10 s with MQTT, 1.5 s without).
// Returns song_id, or "" on failure / timeout (6 min covers a fal cold start).
static String waitForSong(const String &jobId) {
  uint32_t t0 = millis(), lastPoll = millis();
  int notFound = 0;
  g_readySong = g_readyJob = g_failedJob = "";
  while (millis() - t0 < 6 * 60 * 1000UL) {
    spinner(WAIT, millis());
    pollVolume();
    mqttLoop();
    if (g_readyJob == jobId) {
      Serial.printf("song ready via MQTT after %.1f s\n", (millis() - t0) / 1000.0f);
      return g_readySong;
    }
    if (g_failedJob == jobId) { Serial.println("job failed (MQTT)"); return ""; }
    uint32_t every = mqttUp() ? 10000 : 1500;
    if (millis() - lastPoll < every) { delay(20); continue; }
    lastPoll = millis();
    HTTPClient http; WiFiClient plain; WiFiClientSecure tls;
    if (!httpBegin(http, plain, tls, "/v1/jobs/" + jobId)) continue;
    int code = http.GET();
    String resp = code == 200 ? http.getString() : "";
    http.end();
    if (code == 404 && ++notFound >= 3) { Serial.println("job not found on server (restarted?)"); return ""; }
    String st = jsonField(resp, "status");
    Serial.printf("job %s: %s %s (%lus, poll)\n", jobId.c_str(), st.c_str(), jsonField(resp, "progress").c_str(),
                  (millis() - t0) / 1000);
    if (st == "done") return jsonField(resp, "song_id");
    if (st == "failed") { Serial.println("error: " + jsonField(resp, "error")); return ""; }
  }
  return "";
}

static bool readExact(Stream *s, uint8_t *dst, size_t n, uint32_t timeoutMs = 8000) {
  size_t have = 0;
  uint32_t t0 = millis();
  while (have < n && millis() - t0 < timeoutMs) {
    int a = s->available();
    if (a > 0) have += s->readBytes(dst + have, min((size_t)a, n - have));
    else delay(2);
  }
  return have == n;
}

static bool playSong(const String &songId) {
  HTTPClient http; WiFiClient plain; WiFiClientSecure tls;
  if (!httpBegin(http, plain, tls, "/v1/songs/" + songId + "/audio")) return false;
  int code = http.GET();
  if (code != 200) { Serial.printf("audio GET -> %d\n", code); http.end(); return false; }
  Stream *s = http.getStreamPtr();

  // walk RIFF chunks until "data"
  uint8_t hdr[12];
  if (!readExact(s, hdr, 12) || memcmp(hdr, "RIFF", 4) || memcmp(hdr + 8, "WAVE", 4)) { http.end(); return false; }
  uint32_t dataLen = 0;
  while (true) {
    uint8_t ch[8];
    if (!readExact(s, ch, 8)) { http.end(); return false; }
    uint32_t len; memcpy(&len, ch + 4, 4);
    if (!memcmp(ch, "data", 4)) { dataLen = len; break; }
    uint8_t skip[64];
    for (uint32_t left = len + (len & 1); left;) { uint32_t k = min(left, (uint32_t)sizeof(skip)); if (!readExact(s, skip, k)) { http.end(); return false; } left -= k; }
  }
  Serial.printf("playing %s: %.1f s\n", songId.c_str(), dataLen / 2.0f / SAMPLE_RATE);

  const int N = 512;
  int16_t in[N], out[N * 2];
  uint32_t left = dataLen;
  bool skipped = false;
  while (left >= 2) {
    size_t want = min((uint32_t)(N * 2), left & ~1u);
    if (!readExact(s, (uint8_t *)in, want)) break;
    left -= want;
    int frames = want / 2;
    float g = (g_volume / 100.0f) * (g_volume / 100.0f);  // perceptual curve
    for (int i = 0; i < frames; i++) out[2 * i] = out[2 * i + 1] = (int16_t)(in[i] * g);
    size_t w;
    i2s_write(I2S_SPK, out, frames * 4, &w, portMAX_DELAY);
    pollVolume();
    spinner(PLAY, millis());
    if (knobDown()) { skipped = true; break; }  // press to stop
  }
  i2s_zero_dma_buffer(I2S_SPK);
  http.end();
  if (skipped) { while (knobDown()) delay(10); }
  return true;
}

// Heartbeat: tells the server we are online (shows in GET /v1/devices/{id}).
static void reportStatus() {
  HTTPClient http; WiFiClient plain; WiFiClientSecure tls;
  if (!httpBegin(http, plain, tls, String("/v1/devices/") + DEVICE_ID + "/reported")) return;
  http.addHeader("Content-Type", "application/json");
  String body = String("{\"fw\":\"") + FW_VERSION + "\",\"battery\":100,\"rssi\":" + WiFi.RSSI() + ",\"online\":true}";
  int code = http.PUT(body);
  Serial.printf("heartbeat -> %d\n", code);
  http.end();
}

static void printStatus() {
  Serial.printf("fw %s | wifi %s ip %s rssi %d | server %s | mqtt %s | volume %d | encoder %s knob %s\n",
                FW_VERSION, WiFi.status() == WL_CONNECTED ? "OK" : "DOWN", WiFi.localIP().toString().c_str(),
                WiFi.RSSI(), API_BASE, mqttUp() ? "up" : "down", g_volume, g_encoderOk ? "ok" : "MISSING",
                knobDown() ? "DOWN" : "up");
}

// ---------------------------------------------------------------- main
#ifndef WIFI_FALLBACK_SSID
#define WIFI_FALLBACK_SSID ""   // optional open network tried when the main one fails
#endif

static bool tryWifi(const char *ssid, const char *pass) {
  WiFi.disconnect(true);
  delay(100);
  WiFi.mode(WIFI_STA);
  if (pass && strlen(pass)) WiFi.begin(ssid, pass); else WiFi.begin(ssid);
  Serial.printf("Wi-Fi: connecting to %s", ssid);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) { spinner(0x101010, millis()); delay(50); }
  if (WiFi.status() != WL_CONNECTED) { Serial.printf("\nWi-Fi FAILED on %s (status %d)\n", ssid, WiFi.status()); return false; }
  Serial.printf("\nWi-Fi OK on %s, IP %s, RSSI %d dBm\n", ssid, WiFi.localIP().toString().c_str(), WiFi.RSSI());
  // Can we actually reach our server? (open campus networks may block or redirect to a login page)
  HTTPClient http; WiFiClient plain; WiFiClientSecure tls;
  if (httpBegin(http, plain, tls, "/healthz")) {
    http.setTimeout(8000);
    int code = http.GET();
    String body = code > 0 ? http.getString() : "";
    http.end();
    Serial.printf("server check: HTTP %d %s\n", code, body.substring(0, 80).c_str());
    if (code == 200 && body.indexOf("\"ok\":true") >= 0) return true;
    Serial.println("  -> joined Wi-Fi but cannot reach the server (login page or blocked)");
  }
  return false;
}

static void connectWifi() {
  // School network first (open, reliable here); phone hotspot as the backup.
  if (strlen(WIFI_FALLBACK_SSID) && tryWifi(WIFI_FALLBACK_SSID, "")) return;
  if (tryWifi(WIFI_SSID, WIFI_PASS)) return;
  Serial.println("Networks this board can see:");
  int n = WiFi.scanNetworks();
  for (int i = 0; i < n; i++)
    Serial.printf("  %-24s ch%2d %4d dBm %s\n", WiFi.SSID(i).c_str(), WiFi.channel(i), WiFi.RSSI(i),
                  WiFi.encryptionType(i) == WIFI_AUTH_OPEN ? "open" : "");
  WiFi.disconnect(true);
}

void setup() {
  Serial.begin(115200);
  uint32_t w0 = millis();
  while (!Serial && millis() - w0 < 8000) delay(10);  // give a serial monitor time to attach
  delay(300);
  Serial.printf("\nMusePal firmware %s  device=%s  server=%s\n", FW_VERSION, DEVICE_ID, API_BASE);
#ifdef PIN_I2C_POWER
  pinMode(PIN_I2C_POWER, OUTPUT);
  digitalWrite(PIN_I2C_POWER, HIGH);
  delay(20);
#endif
  Wire.begin();
  Wire.setClock(400000);
  g_trellisOk = trellis.begin(ADDR_TRELLIS);
  if (g_trellisOk) trellis.pixels.setBrightness(40);
  for (uint8_t addr : {ADDR_ENCODER, ADDR_ENCODER_ALT}) {
    if (encoder.begin(addr)) {
      g_encoderOk = true;
      encoder.pinMode(ENCODER_SWITCH_PIN, INPUT_PULLUP);
      g_encLast = encoder.getEncoderPosition();
      break;
    }
  }
  Serial.printf("trellis %s, encoder %s, i2s %s\n", g_trellisOk ? "ok" : "MISSING",
                g_encoderOk ? "ok" : "MISSING", i2sInit() ? "ok" : "FAILED");
  connectWifi();
  if (WiFi.status() == WL_CONNECTED) reportStatus();
  fill(IDLE);
  beep(880, 80); beep(1320, 120);
  Serial.println("Ready: hold the knob and hum, let go to make a song.");
}

void loop() {
  static uint32_t lastBeat = 0;
  if (Serial.available()) { Serial.read(); printStatus(); }  // type any key in the monitor for status
  if (WiFi.status() == WL_CONNECTED && millis() - lastBeat > 60000) { lastBeat = millis(); reportStatus(); }
  pollVolume();
  mqttLoop();
  if (WiFi.status() != WL_CONNECTED) { connectWifi(); fill(IDLE); }
  if (!knobDown()) { delay(20); return; }

  levelBar(0, REC);  // instant red feedback before the mic settles
  beep(660, 60);
  size_t len = 0;
  uint8_t *wav = recordHum(&len);
  if (!wav) { Serial.println("too short: hold the knob at least 1.5 s"); fill(IDLE); beep(330, 120); return; }
  beep(990, 60);

  uint32_t t0 = millis();
  String job = uploadHum(wav, len);
  free(wav);
  if (job.isEmpty()) { fill(ERR); beepError(); delay(800); fill(IDLE); return; }
  String song = waitForSong(job);
  if (song.isEmpty()) { fill(ERR); beepError(); delay(800); fill(IDLE); return; }
  Serial.printf("song %s ready after %.1f s\n", song.c_str(), (millis() - t0) / 1000.0f);
  if (!playSong(song)) { fill(ERR); beepError(); delay(800); }
  fill(IDLE);
}
