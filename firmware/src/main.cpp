// MusePal device firmware v0.3
//
//   hold the knob  -> record a hum (red keys, max 12 s)
//   let go         -> upload to the server (yellow spinner; purple = waiting in the AI provider's queue)
//   song ready     -> chime + two white flashes, then play (green = AI song, cyan = quick no-AI version)
//   short press    -> replay the last song
//   turn the knob  -> volume (any time)
//
// If the AI is slow (> ~30 s) the server first sends a quick piano version, then the full AI song.
//
// Server API: docs/API.md. Settings: include/secrets.h (copy from secrets.example.h).

#include <Arduino.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <driver/i2s.h>
#include <esp_core_dump.h>
#include <Adafruit_NeoTrellis.h>
#include <Adafruit_seesaw.h>
#include "pins.h"
#include "secrets.h"
#include <PubSubClient.h>
#if __has_include("certs.h")
#include "certs.h"
#define HAVE_IOT 1
#endif

#define FW_VERSION "0.3.9-demo"

static const i2s_port_t I2S_SPK = I2S_NUM_0;
static const i2s_port_t I2S_MIC = I2S_NUM_1;
static constexpr int SPK_DMA_COUNT = 16;
static constexpr int SPK_DMA_FRAMES = 256;  // 16 x 256 frames = 256 ms of slack against I2C stalls
static constexpr int MAX_AMP_PEAK = 6000;  // amp peak limit while the speaker runs from the 3V pin
// Crash breadcrumbs survive a panic reset (not a power loss): which step of playback ran last.
RTC_NOINIT_ATTR static uint32_t g_crumbMagic, g_crumbStep, g_crumbPos;
#define CRUMB(step) do { g_crumbStep = (step); g_crumbPos = pos; } while (0)
static int g_hpHz = 0;  // serial "H<n>": high-pass cutoff for songs (0 = off)
static int g_dbg = 0;  // serial "D<n>": 0 normal, 1 send silence to amp, 2 skip I2S (delay), 3 no knob/keypad polling
static const int MAX_REC_S = 12;
static const int MIN_REC_MS = 1500;
static const int SHORT_PRESS_MS = 400;  // released sooner = replay, held longer = record

Adafruit_NeoTrellis trellis;
Adafruit_seesaw encoder;
static bool g_trellisOk = false, g_encoderOk = false;
static bool g_speakerOk = false, g_micOk = false;
static int g_pressedKey = -1;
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
static const uint32_t IDLE = 0x000010, REC = 0xA00000, WAIT = 0x302000, QUEUE = 0x200030, PLAY = 0x003000,
                      QUICK = 0x002828, ERR = 0x400000, FLASH = 0x606060;

// ---------------------------------------------------------------- audio
static void i2sInit() {
  i2s_config_t spk = {};
  spk.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
  spk.sample_rate = SAMPLE_RATE;
  spk.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
  spk.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  spk.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  spk.dma_buf_count = SPK_DMA_COUNT;
  spk.dma_buf_len = SPK_DMA_FRAMES;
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

  g_speakerOk = i2s_driver_install(I2S_SPK, &spk, 0, nullptr) == ESP_OK &&
                i2s_set_pin(I2S_SPK, &sp) == ESP_OK;
  g_micOk = i2s_driver_install(I2S_MIC, &mic, 0, nullptr) == ESP_OK &&
            i2s_set_pin(I2S_MIC, &mp) == ESP_OK;
  if (g_speakerOk) i2s_zero_dma_buffer(I2S_SPK);
}

static bool writeSpeaker(const int16_t *pcm, size_t frames) {
  if (!g_speakerOk) return false;
  const size_t bytes = frames * 2 * sizeof(int16_t);
  size_t written = 0;
  esp_err_t result = i2s_write(I2S_SPK, pcm, bytes, &written, pdMS_TO_TICKS(250));
  if (result == ESP_OK && written == bytes) return true;
  Serial.printf("I2S speaker write: error %d, %u/%u bytes\n", result, (unsigned)written, (unsigned)bytes);
  return false;
}

// i2s_write queues PCM. Send one ring of silence to let the last audible frames reach the amp.
static bool drainSpeaker() {
  const int16_t silence[SPK_DMA_FRAMES * 2] = {};
  for (int i = 0; i <= SPK_DMA_COUNT; i++) {
    if (!writeSpeaker(silence, SPK_DMA_FRAMES)) return false;
  }
  return true;
}

static void beep(float freq, int ms) {
  if (!g_speakerOk || g_volume == 0) { delay(ms); return; }
  int16_t pcm[SPK_DMA_FRAMES * 2];
  float phase = 0, step = 2.0f * PI * freq / SAMPLE_RATE;
  const int total = SAMPLE_RATE * ms / 1000;
  const int fade = SAMPLE_RATE / 200;
  const int amp = 80 * g_volume;
  for (int done = 0; done < total; done += SPK_DMA_FRAMES) {
    int count = min(SPK_DMA_FRAMES, total - done);
    for (int i = 0; i < count; i++) {
      int edge = min(done + i, total - 1 - done - i);
      float gain = min(edge, fade) / (float)fade;
      int16_t sample = (int16_t)(amp * gain * sinf(phase));
      phase += step;
      if (phase > 2 * PI) phase -= 2 * PI;
      pcm[2 * i] = pcm[2 * i + 1] = sample;
    }
    if (!writeSpeaker(pcm, count)) return;
  }
  drainSpeaker();
}

static void beepError() { beep(220, 150); beep(165, 220); }

static void announce() {
  for (int k = 0; k < 2; k++) {
    fill(FLASH);
    beep(k == 0 ? 1319.0f : 988.0f, k == 0 ? 100 : 140);
    fill(0);
    delay(70);
  }
}

// ---------------------------------------------------------------- input
static void onTrellisKey(keyEvent event) {
  if (event.bit.NUM < 16 && event.bit.EDGE == SEESAW_KEYPAD_EDGE_RISING) g_pressedKey = event.bit.NUM;
}

static void pollKeyboard() {
  if (!g_trellisOk) return;
  trellis.read(false);
  if (g_pressedKey < 0) return;
  static const uint8_t semitones[16] = {0, 2, 4, 5, 7, 9, 11, 12, 14, 16, 17, 19, 21, 23, 24, 26};
  static const uint32_t rowColours[] = {0xC02010, 0x20A010, 0x1060C0, 0xA020C0};
  int key = g_pressedKey;
  g_pressedKey = -1;
  float frequency = 261.626f * powf(2.0f, semitones[key] / 12.0f);
  trellis.pixels.setPixelColor(key, rowColours[key / 4]);
  trellis.pixels.show();
  Serial.printf("key %d: %.0f Hz\n", key + 1, frequency);
  beep(frequency, 95);
  trellis.pixels.setPixelColor(key, IDLE);
  trellis.pixels.show();
}

static void discardKeyboard() {
  if (g_trellisOk) trellis.read(false);
  g_pressedKey = -1;
}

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
  if (!g_micOk) return nullptr;
  // Each SPH0645 slot is high-passed (~80 Hz) on its own; we keep the louder
  // mic, then normalise. Averaging the two let DC drift swamp a quiet hum.
  const size_t maxSamples = (size_t)SAMPLE_RATE * MAX_REC_S;
  uint8_t *wav = (uint8_t *)ps_malloc(44 + maxSamples * 2);
  int16_t *alt = (int16_t *)ps_malloc(maxSamples * 2);
  if (!wav || !alt) { free(wav); free(alt); return nullptr; }
  int16_t *pcm = (int16_t *)(wav + 44);
  int32_t raw[512];  // 256 stereo frames
  size_t n = 0, got = 0;
  float lp[2] = {0, 0}, prev[2] = {0, 0}, hp[2] = {0, 0}, peak = 0;
  double energy[2] = {0, 0};
  const float a = 0.97f;  // one-pole high-pass, ~80 Hz at 16 kHz
  i2s_zero_dma_buffer(I2S_MIC);
  for (int i = 0; i < 12; i++) {  // ~200 ms: let the mics settle, prime the filters
    if (i2s_read(I2S_MIC, raw, sizeof(raw), &got, pdMS_TO_TICKS(100)) != ESP_OK) break;
    for (int f = 0; f < (int)(got / 8); f++)
      for (int c = 0; c < 2; c++) { float s = raw[2 * f + c] >> 14; lp[c] += 0.01f * (s - lp[c]); prev[c] = s; }
  }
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
    discardKeyboard();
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
  Serial.printf("recorded %u samples (%.1f s)\n", (unsigned)n, n / (float)SAMPLE_RATE);
  if (n < SAMPLE_RATE * MIN_REC_MS / 1000) { free(wav); return nullptr; }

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
static String g_readySong, g_readyJob, g_failedJob;   // full AI song
static String g_quickSong, g_quickJob;                // quick no-AI version (sent when the AI is slow)
static String g_stageJob, g_stage;                    // job_status: fal_queue / generating

static void onMqtt(char *topic, byte *payload, unsigned len) {
  String body; body.reserve(len);
  for (unsigned i = 0; i < len; i++) body += (char)payload[i];
  String t(topic);
  Serial.printf("mqtt <- %s %s\n", topic, body.c_str());
  if (t.endsWith("/song_ready")) {
    if (jsonField(body, "kind") == "quick") { g_quickJob = jsonField(body, "job_id"); g_quickSong = jsonField(body, "song_id"); }
    else { g_readyJob = jsonField(body, "job_id"); g_readySong = jsonField(body, "song_id"); }
  }
  else if (t.endsWith("/job_status")) { g_stageJob = jsonField(body, "job_id"); g_stage = jsonField(body, "stage"); }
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
    g_mqtt.subscribe((base + "job_status").c_str(), 1);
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

struct Ready { String song; bool quick; };

// One HTTP look at the job (fallback when MQTT is down or a message was missed).
static String pollJob(const String &jobId, String *status, String *stage, String *preview) {
  HTTPClient http; WiFiClient plain; WiFiClientSecure tls;
  if (!httpBegin(http, plain, tls, "/v1/jobs/" + jobId)) return "";
  int code = http.GET();
  String resp = code == 200 ? http.getString() : "";
  http.end();
  if (code == 404) { *status = "missing"; return ""; }
  *status = jsonField(resp, "status");
  *stage = jsonField(resp, "stage");
  *preview = jsonField(resp, "preview_song_id");
  if (*preview == "null") *preview = "";
  String song = jsonField(resp, "song_id");
  return song == "null" ? "" : song;
}

// Waits for the first playable song: the full AI song, or the quick version if the AI is slow.
// Yellow spinner while generating, purple while waiting in the AI provider's queue.
// Returns song "" on failure / timeout (6 min).
static Ready waitForSong(const String &jobId) {
  uint32_t t0 = millis(), lastPoll = millis();
  int notFound = 0;
  bool queued = false;
  g_readySong = g_readyJob = g_failedJob = g_quickSong = g_quickJob = g_stageJob = g_stage = "";
  while (millis() - t0 < 6 * 60 * 1000UL) {
    spinner(queued ? QUEUE : WAIT, millis());
    pollVolume();
    pollKeyboard();
    mqttLoop();
    if (g_stageJob == jobId) {
      bool q = g_stage == "fal_queue";
      if (q != queued) Serial.printf("job %s: %s (%.0f s)\n", jobId.c_str(), q ? "waiting in AI queue" : "AI generating",
                                     (millis() - t0) / 1000.0f);
      queued = q;
      g_stageJob = "";
    }
    if (g_readyJob == jobId) {
      Serial.printf("song ready via MQTT after %.1f s\n", (millis() - t0) / 1000.0f);
      return {g_readySong, false};
    }
    if (g_quickJob == jobId) {
      Serial.printf("quick version ready via MQTT after %.1f s (AI still working)\n", (millis() - t0) / 1000.0f);
      return {g_quickSong, true};
    }
    if (g_failedJob == jobId) { Serial.println("job failed (MQTT)"); return {"", false}; }
    uint32_t every = mqttUp() ? 10000 : 1500;
    if (millis() - lastPoll < every) { delay(20); continue; }
    lastPoll = millis();
    String st, stage, preview;
    String song = pollJob(jobId, &st, &stage, &preview);
    if (st == "missing" && ++notFound >= 3) { Serial.println("job not found on server (restarted?)"); return {"", false}; }
    Serial.printf("job %s: %s %s (%lus, poll)\n", jobId.c_str(), st.c_str(), stage.c_str(), (millis() - t0) / 1000);
    queued = stage == "fal_queue";
    if (st == "done" && song.length() && song != preview) return {song, false};
    if (preview.length()) return {preview, true};
    if (st == "done") return {song, false};
    if (st == "failed") return {"", false};
  }
  return {"", false};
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

static bool playSong(const String &songId, uint32_t colour = PLAY) {
  if (!g_speakerOk) return false;
  HTTPClient http; WiFiClient plain; WiFiClientSecure tls;
  if (!httpBegin(http, plain, tls, "/v1/songs/" + songId + "/audio")) return false;
  int code = http.GET();
  if (code != 200) { Serial.printf("audio GET -> %d\n", code); http.end(); return false; }
  Stream *s = http.getStreamPtr();

  // The device endpoint serves 16 kHz, signed 16-bit mono PCM. Other WAVs need resampling on the server.
  uint8_t hdr[12];
  if (!readExact(s, hdr, 12) || memcmp(hdr, "RIFF", 4) || memcmp(hdr + 8, "WAVE", 4)) { http.end(); return false; }
  const uint8_t pcmFormat[] = {1, 0, 1, 0, SAMPLE_RATE & 255, SAMPLE_RATE >> 8, 0, 0};
  bool validFormat = false;
  uint32_t dataLen = 0;
  while (true) {
    uint8_t ch[8];
    if (!readExact(s, ch, 8)) { http.end(); return false; }
    uint32_t len; memcpy(&len, ch + 4, 4);
    if (!memcmp(ch, "data", 4)) { dataLen = len; break; }
    if (!memcmp(ch, "fmt ", 4)) {
      uint8_t fmt[16];
      if (len < sizeof(fmt) || !readExact(s, fmt, sizeof(fmt))) { http.end(); return false; }
      validFormat = !memcmp(fmt, pcmFormat, sizeof(pcmFormat)) && fmt[12] == 2 && fmt[13] == 0 &&
                    fmt[14] == 16 && fmt[15] == 0;
      len -= sizeof(fmt);
    }
    uint8_t skip[64];
    for (uint32_t left = len + (len & 1); left;) { uint32_t k = min(left, (uint32_t)sizeof(skip)); if (!readExact(s, skip, k)) { http.end(); return false; } left -= k; }
  }
  if (!validFormat || dataLen == 0 || dataLen % 2 != 0) {
    Serial.println("unsupported WAV: expected 16 kHz, 16-bit, mono PCM");
    http.end();
    return false;
  }
  float totalS = dataLen / 2.0f / SAMPLE_RATE;

  // Download the whole song into PSRAM first, then play with the radio idle. Streaming straight to
  // I2S while Wi-Fi receives left the speaker silent on the demo board even though beeps worked.
  int16_t *pcm = (int16_t *)ps_malloc(dataLen);
  uint32_t got = 0;
  if (pcm) {
    uint32_t t0 = millis();
    while (got < dataLen) {
      uint32_t want = min((uint32_t)4096, dataLen - got);
      if (!readExact(s, (uint8_t *)pcm + got, want)) break;
      got += want;
      spinner(colour, millis());
    }
    http.end();
    Serial.printf("downloaded %u of %u bytes in %lu ms\n", (unsigned)got, (unsigned)dataLen, millis() - t0);
    if (got < 2) { free(pcm); return false; }
  } else {
    Serial.println("PSRAM allocation failed; streaming instead");
  }

  int16_t peakIn = 0, peakOut = 0;
  for (uint32_t i = 0; pcm && i < got / 2; i++) peakIn = max(peakIn, (int16_t)abs(pcm[i]));
  Serial.printf("playing %s: %.1f s, volume %d, peak in %d\n", songId.c_str(), totalS, g_volume, peakIn);

  // Static, not on the stack: the 8 KB loop stack overflowed here ("Stack canary watchpoint triggered").
  static const int N = 512;
  static int16_t in[N], out[N * 2];
  uint32_t left = pcm ? got : dataLen, pos = 0;
  bool skipped = false;
  bool audioOk = true;
  uint32_t lastReport = millis();
  float hpA = g_hpHz > 0 ? 1.0f / (1.0f + 2.0f * PI * g_hpHz / SAMPLE_RATE) : 0, hpX = 0, hpY = 0;
  g_crumbMagic = 0xC0FFEE;
  Serial.printf("debug mode %d\n", g_dbg);
  while (left >= 2) {
    size_t want = min((uint32_t)(N * 2), left & ~1u);
    CRUMB(1);
    if (pcm) memcpy(in, (uint8_t *)pcm + pos, want);
    else if (!readExact(s, (uint8_t *)in, want)) break;
    int frames = want / 2;
    CRUMB(2);
    float g = (g_volume / 100.0f) * (g_volume / 100.0f);  // perceptual curve
    if (g_dbg == 1) g = 0;
    // Keep peaks near the beep level the board is known to handle (big peaks reset it on weak 3V power).
    for (int i = 0; i < frames; i++) {
      float x = in[i];
      if (hpA > 0) { hpY = hpA * (hpY + x - hpX); hpX = x; x = hpY; }
      int16_t v = (int16_t)constrain(x * g, -32767.0f, 32767.0f);
      out[2 * i] = out[2 * i + 1] = v;
      peakOut = max(peakOut, (int16_t)abs(v));
    }
    CRUMB(3);
    if (g_dbg == 2) delay(frames * 1000 / SAMPLE_RATE);
    else audioOk = writeSpeaker(out, frames);
    if (!audioOk) break;
    left -= want; pos += want;
    CRUMB(4);
    if (millis() - lastReport >= 1000) {
      lastReport = millis();
      Serial.printf("  t=%.1f s  peak to amp %d (beep is about %d)\n", pos / 2.0f / SAMPLE_RATE, peakOut, 80 * g_volume);
      peakOut = 0;
    }
    if (g_dbg == 3) continue;
    // I2C to the knob/keypad is slow (and sometimes errors); doing it every 32 ms chunk starved the amp
    // and turned the song into buzzing. Poll the knob every 100 ms, animate the keypad every 250 ms.
    static uint32_t lastKnob = 0, lastLed = 0;
    if (millis() - lastKnob >= 100) {
      lastKnob = millis();
      CRUMB(5);
      pollVolume();
      CRUMB(7);
      if (knobDown()) { skipped = true; break; }  // press to stop
    }
    if (millis() - lastLed >= 250) { lastLed = millis(); CRUMB(6); spinner(colour, millis()); }
  }
  discardKeyboard();
  CRUMB(8);
  if (pcm) free(pcm); else http.end();
  if (skipped) i2s_zero_dma_buffer(I2S_SPK);
  else if (audioOk) audioOk = drainSpeaker();
  float playedS = (pos) / 2.0f / SAMPLE_RATE;
  if (!pcm) playedS = (dataLen - left) / 2.0f / SAMPLE_RATE;
  if (skipped) Serial.printf("play end: stopped by knob at %.1f of %.1f s\n", playedS, totalS);
  else if (!audioOk || left >= 2) Serial.printf("play end: CUT OFF (%s) at %.1f of %.1f s\n", audioOk ? "network" : "I2S", playedS, totalS);
  else Serial.printf("play end: finished (%.1f s)\n", totalS);
  if (skipped) { while (knobDown()) delay(10); }
  g_crumbMagic = 0;
  return skipped || (audioOk && left < 2);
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

SET_LOOP_TASK_STACK_SIZE(16 * 1024);  // HTTP + TLS + audio buffers need more than the default 8 KB

void setup() {
  Serial.begin(115200);
  uint32_t w0 = millis();
  while (!Serial && millis() - w0 < 8000) delay(10);  // give a serial monitor time to attach
  delay(300);
  Serial.printf("\nMusePal firmware %s  device=%s  server=%s\n", FW_VERSION, DEVICE_ID, API_BASE);
  {
    static const char *names[] = {"unknown", "power-on", "external pin", "software", "PANIC (crash)", "interrupt watchdog",
                                  "task watchdog", "other watchdog", "deep sleep", "BROWNOUT (power dip)", "SDIO"};
    int r = (int)esp_reset_reason();
    Serial.printf("last reset reason: %s\n", r >= 0 && r < 11 ? names[r] : "?");
    if (g_crumbMagic == 0xC0FFEE)
      Serial.printf("crash breadcrumb: playback step %u at byte %u\n", (unsigned)g_crumbStep, (unsigned)g_crumbPos);
    g_crumbMagic = 0;
    if (r == ESP_RST_PANIC || r == ESP_RST_TASK_WDT || r == ESP_RST_INT_WDT || r == ESP_RST_WDT) {
      esp_core_dump_summary_t *sum = (esp_core_dump_summary_t *)malloc(sizeof(esp_core_dump_summary_t));
      if (sum && esp_core_dump_get_summary(sum) == ESP_OK) {
        Serial.printf("crash dump: task %s pc 0x%08x cause %u vaddr 0x%08x\nbacktrace:", sum->exc_task,
                      (unsigned)sum->exc_pc, (unsigned)sum->ex_info.exc_cause, (unsigned)sum->ex_info.exc_vaddr);
        for (uint32_t i = 0; i < sum->exc_bt_info.depth && i < 16; i++) Serial.printf(" 0x%08x", (unsigned)sum->exc_bt_info.bt[i]);
        Serial.println();
      } else Serial.println("crash dump: none readable");
      free(sum);
    }
  }
#ifdef PIN_I2C_POWER
  pinMode(PIN_I2C_POWER, OUTPUT);
  digitalWrite(PIN_I2C_POWER, HIGH);
  delay(20);
#endif
  Wire.begin();
  Wire.setClock(400000);
  g_trellisOk = trellis.begin(ADDR_TRELLIS);
  if (g_trellisOk) {
    trellis.pixels.setBrightness(40);
    for (uint8_t i = 0; i < 16; i++) {
      trellis.activateKey(i, SEESAW_KEYPAD_EDGE_RISING, true);
      trellis.registerCallback(i, onTrellisKey);
    }
  }
  for (uint8_t addr : {ADDR_ENCODER, ADDR_ENCODER_ALT}) {
    if (encoder.begin(addr)) {
      g_encoderOk = true;
      encoder.pinMode(ENCODER_SWITCH_PIN, INPUT_PULLUP);
      g_encLast = encoder.getEncoderPosition();
      break;
    }
  }
  i2sInit();
  Serial.printf("trellis %s, encoder %s, speaker I2S %s, mic I2S %s\n", g_trellisOk ? "ok" : "MISSING",
                g_encoderOk ? "ok" : "MISSING", g_speakerOk ? "ok" : "FAILED", g_micOk ? "ok" : "FAILED");
  WiFi.setAutoReconnect(true);
  connectWifi();
  if (WiFi.status() == WL_CONNECTED) reportStatus();
  fill(IDLE);
  discardKeyboard();
  beep(880, 80); beep(1320, 120);
  Serial.println("Ready: hold the knob and hum, let go to make a song.");
}

static String g_lastSong;          // for short-press replay (full version once it arrives)
static String g_pendingJob;        // heard the quick version, still waiting for the full AI song
static uint32_t g_pendingSince = 0, g_pendingPoll = 0;

static void playAnnounced(const String &song, bool quick) {
  announce();
  if (playSong(song, quick ? QUICK : PLAY)) g_lastSong = song;
  else { fill(ERR); beepError(); delay(800); }
  fill(IDLE);
}

// After the quick version: play the full AI song as soon as it arrives (MQTT, or an HTTP poll every 10 s).
static void checkPending() {
  if (g_pendingJob.isEmpty()) return;
  String full;
  if (g_readyJob == g_pendingJob) full = g_readySong;
  if (g_failedJob == g_pendingJob || millis() - g_pendingSince > 6 * 60 * 1000UL) {
    Serial.println("full version not coming (failed / timeout); keeping the quick one");
    g_pendingJob = "";
    return;
  }
  if (full.isEmpty() && millis() - g_pendingPoll > (mqttUp() ? 10000UL : 3000UL)) {
    g_pendingPoll = millis();
    String st, stage, preview;
    String song = pollJob(g_pendingJob, &st, &stage, &preview);
    if (st == "done" && song.length() && song != preview) full = song;
    else if (st == "done" || st == "failed" || st == "missing") {
      Serial.println("full version not coming; keeping the quick one");
      g_pendingJob = "";
      return;
    }
  }
  if (full.length()) {
    Serial.printf("full AI song %s arrived %.1f s after the quick version\n", full.c_str(),
                  (millis() - g_pendingSince) / 1000.0f);
    g_pendingJob = "";
    playAnnounced(full, false);
  }
}

void loop() {
  static uint32_t lastBeat = 0;
  if (Serial.available()) {
    int c = Serial.read();
    if (c == 'T') beep(1000, 500);  // check the amp and speaker without using a song
    else if (c == 'L') {            // 2 s tone as loud as a song at this volume (no network)
      int16_t pcm[SPK_DMA_FRAMES * 2];
      float ph = 0, amp = 30000.0f * (g_volume / 100.0f) * (g_volume / 100.0f);
      Serial.printf("loud tone: amplitude %.0f\n", amp);
      for (int done = 0; done < SAMPLE_RATE * 2; done += SPK_DMA_FRAMES) {
        for (int i = 0; i < SPK_DMA_FRAMES; i++) {
          int16_t v = (int16_t)(amp * sinf(ph)); ph += 2 * PI * 440 / SAMPLE_RATE; if (ph > 2 * PI) ph -= 2 * PI;
          pcm[2 * i] = pcm[2 * i + 1] = v;
        }
        if (!writeSpeaker(pcm, SPK_DMA_FRAMES)) break;
      }
      drainSpeaker();
    } else if (c == 'P') {  // "P" replays the last song, "P<song id>" plays that one
      String id = Serial.readStringUntil('\n'); id.trim();
      if (id.isEmpty()) id = g_lastSong;
      if (id.isEmpty()) Serial.println("no song yet");
      else { g_lastSong = id; playSong(id); }
    } else if (c == 'V' || c == 'G') {
      String arg = Serial.readStringUntil('\n'); arg.trim();
      g_volume = constrain((int)arg.toInt(), 0, 100); Serial.printf("set volume '%s' -> %d\n", arg.c_str(), g_volume);
    } else if (c == 'H') { g_hpHz = Serial.readStringUntil('\n').toInt(); Serial.printf("high-pass %d Hz\n", g_hpHz);
    } else if (c == 'D') { g_dbg = Serial.readStringUntil('\n').toInt(); Serial.printf("debug mode %d\n", g_dbg);
    } else if (c != '\n' && c != '\r') printStatus();
  }
  if (WiFi.status() == WL_CONNECTED && millis() - lastBeat > 60000) { lastBeat = millis(); reportStatus(); }
  pollVolume();
  mqttLoop();
  checkPending();
  if (!knobDown()) { pollKeyboard(); delay(10); return; }

  // short press = replay the last song; hold = record
  uint32_t p0 = millis();
  while (knobDown() && millis() - p0 < SHORT_PRESS_MS) delay(10);
  if (!knobDown()) {
    if (g_lastSong.isEmpty()) { Serial.println("short press: no song to replay yet (hold to hum)"); beep(330, 120); return; }
    if (WiFi.status() != WL_CONNECTED) connectWifi();
    Serial.printf("short press: replay %s\n", g_lastSong.c_str());
    playAnnounced(g_lastSong, false);
    return;
  }

  levelBar(0, REC);  // instant red feedback before the mic settles
  beep(660, 60);
  size_t len = 0;
  uint8_t *wav = recordHum(&len);
  while (knobDown()) { discardKeyboard(); delay(10); }
  if (!wav) { Serial.println("no recording: hold the knob about 3 s; check microphone I2S if it persists"); fill(IDLE); beep(330, 120); return; }
  spinner(WAIT, millis());
  beep(990, 60);

  uint32_t t0 = millis();
  g_pendingJob = "";
  if (WiFi.status() != WL_CONNECTED) connectWifi();
  String job = uploadHum(wav, len);
  free(wav);
  if (job.isEmpty()) { fill(ERR); beepError(); delay(800); fill(IDLE); return; }
  Ready r = waitForSong(job);
  if (r.song.isEmpty()) { fill(ERR); beepError(); delay(800); fill(IDLE); return; }
  Serial.printf("%s %s ready after %.1f s\n", r.quick ? "quick version" : "song", r.song.c_str(), (millis() - t0) / 1000.0f);
  if (r.quick) { g_pendingJob = job; g_pendingSince = g_pendingPoll = millis(); }
  playAnnounced(r.song, r.quick);
  mqttLoop();
  checkPending();  // full version may have arrived while the quick one was playing
}
