// MusePal hardware self-test
// Wire everything (en/MusePal_Wiring_Guide.md), flash this, open the serial monitor.
// It runs every test in order and prints PASS / FAIL / SKIP for each part.
// Serial commands:  a = run all again,  1..10 = run one test,  h = help

#include <Arduino.h>
#include <Wire.h>
#include <WiFi.h>
#include <math.h>
#include <driver/i2s.h>
#include <Adafruit_NeoTrellis.h>
#include <Adafruit_seesaw.h>
#include <Adafruit_LSM6DSOX.h>
#include "pins.h"

// ---------------------------------------------------------------- results
enum Result { NOT_RUN, R_PASS, R_FAIL, R_SKIP };
static const char *resultName(Result r) {
  switch (r) { case R_PASS: return "PASS"; case R_FAIL: return "FAIL"; case R_SKIP: return "SKIP"; default: return "-"; }
}

struct Test {
  const char *name;
  Result (*fn)();
  Result result;
  String note;
};

static String g_note;  // each test writes a one-line note here

// ---------------------------------------------------------------- devices
Adafruit_NeoTrellis trellis;
Adafruit_seesaw encoder;
Adafruit_LSM6DSOX imu;
static bool g_trellisOk = false, g_encoderOk = false, g_imuOk = false, g_i2sOk = false;
static uint8_t g_encoderAddr = 0;

static bool i2cPresent(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}

static uint32_t rgb(uint8_t r, uint8_t g, uint8_t b) { return ((uint32_t)r << 16) | ((uint32_t)g << 8) | b; }

static void trellisFill(uint32_t c) {
  if (!g_trellisOk) return;
  for (int i = 0; i < 16; i++) trellis.pixels.setPixelColor(i, c);
  trellis.pixels.show();
}

// Wait for serial input or timeout. Returns true if the user typed 's' (skip).
static bool userSkipped() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == 's' || c == 'S') return true;
  }
  return false;
}

// ---------------------------------------------------------------- I2S
static const i2s_port_t I2S_SPK = I2S_NUM_0;
static const i2s_port_t I2S_MIC = I2S_NUM_1;

static bool i2sInit() {
  // Speaker: 16-bit stereo out
  i2s_config_t spk = {};
  spk.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
  spk.sample_rate = SAMPLE_RATE;
  spk.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
  spk.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  spk.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  spk.dma_buf_count = 4;
  spk.dma_buf_len = 256;
  spk.tx_desc_auto_clear = true;
  i2s_pin_config_t spkPins = {};
  spkPins.mck_io_num = I2S_PIN_NO_CHANGE;
  spkPins.bck_io_num = PIN_AMP_BCLK;
  spkPins.ws_io_num = PIN_AMP_WS;
  spkPins.data_out_num = PIN_AMP_DATA;
  spkPins.data_in_num = I2S_PIN_NO_CHANGE;

  // Mics: 32-bit stereo in (SPH0645 sends 18-bit data in a 32-bit slot)
  i2s_config_t mic = {};
  mic.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
  mic.sample_rate = SAMPLE_RATE;
  mic.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
  mic.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  mic.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  mic.dma_buf_count = 4;
  mic.dma_buf_len = 256;
  i2s_pin_config_t micPins = {};
  micPins.mck_io_num = I2S_PIN_NO_CHANGE;
  micPins.bck_io_num = PIN_MIC_BCLK;
  micPins.ws_io_num = PIN_MIC_WS;
  micPins.data_out_num = I2S_PIN_NO_CHANGE;
  micPins.data_in_num = PIN_MIC_DATA;

  if (i2s_driver_install(I2S_SPK, &spk, 0, NULL) != ESP_OK) return false;
  if (i2s_set_pin(I2S_SPK, &spkPins) != ESP_OK) return false;
  if (i2s_driver_install(I2S_MIC, &mic, 0, NULL) != ESP_OK) return false;
  if (i2s_set_pin(I2S_MIC, &micPins) != ESP_OK) return false;
  i2s_zero_dma_buffer(I2S_SPK);
  return true;
}

// Tone player runs as its own task so we can record at the same time.
struct ToneJob { float freq; int ms; int16_t amp; };
static volatile bool g_toneDone = true;

static void toneTask(void *arg) {
  ToneJob job = *(ToneJob *)arg;
  delete (ToneJob *)arg;
  const int frames = 256;
  int16_t buf[frames * 2];
  float phase = 0, step = 2.0f * PI * job.freq / SAMPLE_RATE;
  int total = (int)((long)SAMPLE_RATE * job.ms / 1000);
  for (int done = 0; done < total; done += frames) {
    for (int i = 0; i < frames; i++) {
      int16_t s = (int16_t)(job.amp * sinf(phase));
      phase += step;
      if (phase > 2 * PI) phase -= 2 * PI;
      buf[2 * i] = s;
      buf[2 * i + 1] = s;
    }
    size_t written;
    i2s_write(I2S_SPK, buf, sizeof(buf), &written, portMAX_DELAY);
  }
  i2s_zero_dma_buffer(I2S_SPK);
  g_toneDone = true;
  vTaskDelete(NULL);
}

static void playTone(float freq, int ms, int16_t amp) {
  g_toneDone = false;
  xTaskCreatePinnedToCore(toneTask, "tone", 4096, new ToneJob{freq, ms, amp}, 5, NULL, 1);
}

// Record n stereo frames into two float arrays (DC removed, 18-bit scale).
static bool recordFrames(float *ch0, float *ch1, int n) {
  int32_t *raw = (int32_t *)ps_malloc(n * 2 * sizeof(int32_t));
  if (!raw) return false;
  i2s_zero_dma_buffer(I2S_MIC);
  // throw away the first 100 ms (mic start-up)
  size_t got = 0;
  int32_t tmp[256];
  for (int i = 0; i < SAMPLE_RATE / 10 / 128; i++) i2s_read(I2S_MIC, tmp, sizeof(tmp), &got, pdMS_TO_TICKS(100));
  size_t want = n * 2 * sizeof(int32_t), have = 0;
  while (have < want) {
    if (i2s_read(I2S_MIC, (uint8_t *)raw + have, want - have, &got, pdMS_TO_TICKS(500)) != ESP_OK || got == 0) break;
    have += got;
  }
  if (have < want) { free(raw); return false; }
  double m0 = 0, m1 = 0;
  for (int i = 0; i < n; i++) {
    ch0[i] = (float)(raw[2 * i] >> 14);
    ch1[i] = (float)(raw[2 * i + 1] >> 14);
    m0 += ch0[i]; m1 += ch1[i];
  }
  m0 /= n; m1 /= n;
  for (int i = 0; i < n; i++) { ch0[i] -= m0; ch1[i] -= m1; }
  free(raw);
  return true;
}

static float rmsDbfs(const float *x, int n) {
  double s = 0;
  for (int i = 0; i < n; i++) s += (double)x[i] * x[i];
  double rms = sqrt(s / n);
  if (rms < 1e-9) return -200;
  return 20.0 * log10(rms / 131072.0);  // 18-bit full scale
}

// Goertzel: energy of one frequency
static float goertzel(const float *x, int n, float freq) {
  float coeff = 2.0f * cosf(2.0f * PI * freq / SAMPLE_RATE);
  float s1 = 0, s2 = 0;
  for (int i = 0; i < n; i++) {
    float s = x[i] + coeff * s1 - s2;
    s2 = s1; s1 = s;
  }
  return s1 * s1 + s2 * s2 - coeff * s1 * s2;
}

// ---------------------------------------------------------------- tests

// 1. Board: PSRAM, flash, chip
static Result testBoard() {
  uint32_t psram = ESP.getPsramSize(), flash = ESP.getFlashChipSize();
  g_note = String(ESP.getChipModel()) + ", flash " + flash / 1024 + " KB, PSRAM " + psram / 1024 + " KB";
  return (psram >= 1500 * 1024 && flash >= 4 * 1024 * 1024 - 1) ? R_PASS : R_FAIL;
}

// 2. I2C scan
static Result testI2cScan() {
  String found;
  for (uint8_t a = 1; a < 127; a++) {
    if (i2cPresent(a)) { char b[8]; snprintf(b, sizeof(b), "0x%02X ", a); found += b; }
  }
  bool trellisSeen = i2cPresent(ADDR_TRELLIS);
  bool encSeen = i2cPresent(ADDR_ENCODER) || i2cPresent(ADDR_ENCODER_ALT);
  bool imuSeen = i2cPresent(ADDR_IMU) || i2cPresent(ADDR_IMU_ALT);
  g_note = "found: " + (found.length() ? found : String("nothing"));
  if (!trellisSeen) g_note += "| missing NeoTrellis 0x2E ";
  if (!encSeen) g_note += "| missing encoder 0x37/0x36 ";
  if (!imuSeen) g_note += "| missing IMU 0x6A ";
  return (trellisSeen && encSeen && imuSeen) ? R_PASS : R_FAIL;
}

// 3. NeoTrellis LEDs (visual check)
static Result testTrellisLeds() {
  if (!g_trellisOk) { g_note = "NeoTrellis not found at 0x2E"; return R_FAIL; }
  uint32_t colors[] = {rgb(255, 0, 0), rgb(0, 255, 0), rgb(0, 0, 255), rgb(255, 255, 255)};
  for (uint32_t c : colors) {
    for (int i = 0; i < 16; i++) { trellis.pixels.setPixelColor(i, c); trellis.pixels.show(); delay(25); }
  }
  trellisFill(0);
  g_note = "watch: all 16 keys should light red, green, blue, white";
  return R_PASS;
}

// 4. NeoTrellis keys (interactive)
static volatile bool g_keyPressed[16];
static void onKey(keyEvent evt) {
  uint8_t k = evt.bit.NUM;
  if (k < 16 && evt.bit.EDGE == SEESAW_KEYPAD_EDGE_RISING) {
    g_keyPressed[k] = true;
    trellis.pixels.setPixelColor(k, rgb(0, 255, 0));
    trellis.pixels.show();
  }
}

static Result testTrellisKeys() {
  if (!g_trellisOk) { g_note = "NeoTrellis not found"; return R_FAIL; }
  for (int i = 0; i < 16; i++) g_keyPressed[i] = false;
  trellisFill(rgb(40, 0, 0));
  Serial.println("   >> Press EVERY key once (they turn green). 30 s. Type 's' to skip.");
  uint32_t t0 = millis();
  int count = 0;
  while (millis() - t0 < 30000 && count < 16) {
    if (userSkipped()) break;
    trellis.read();
    count = 0;
    for (int i = 0; i < 16; i++) count += g_keyPressed[i];
    delay(20);
  }
  trellisFill(0);
  String missing;
  for (int i = 0; i < 16; i++) if (!g_keyPressed[i]) missing += String(i) + " ";
  g_note = String(count) + "/16 keys";
  if (count == 16) return R_PASS;
  if (count == 0) { g_note += " (no input)"; return R_SKIP; }
  g_note += ", not pressed: " + missing;
  return R_FAIL;
}

// 5. Encoder (interactive)
static Result testEncoder() {
  if (!g_encoderOk) { g_note = "encoder not found at 0x37 or 0x36"; return R_FAIL; }
  int32_t start = encoder.getEncoderPosition();
  int32_t minP = start, maxP = start;
  bool pressed = false;
  Serial.println("   >> Turn the knob both ways and press it. 20 s. Type 's' to skip.");
  uint32_t t0 = millis();
  while (millis() - t0 < 20000) {
    if (userSkipped()) break;
    int32_t p = encoder.getEncoderPosition();
    minP = min(minP, p); maxP = max(maxP, p);
    if (!encoder.digitalRead(ENCODER_SWITCH_PIN)) pressed = true;
    if (maxP - start >= 3 && start - minP >= 3 && pressed) break;
    delay(10);
  }
  char b[96];
  snprintf(b, sizeof(b), "addr 0x%02X, turned +%ld / -%ld, press %s", g_encoderAddr,
           (long)(maxP - start), (long)(start - minP), pressed ? "yes" : "no");
  g_note = b;
  bool turned = (maxP - start >= 3) && (start - minP >= 3);
  if (turned && pressed) return R_PASS;
  if (maxP == minP && !pressed) { g_note += " (no input)"; return R_SKIP; }
  return R_FAIL;
}

// 6. IMU: gravity at rest, then shake
static Result testImu() {
  if (!g_imuOk) { g_note = "LSM6DSOX not found at 0x6A/0x6B"; return R_FAIL; }
  sensors_event_t a, g, t;
  float sum = 0;
  for (int i = 0; i < 20; i++) {
    imu.getEvent(&a, &g, &t);
    sum += sqrtf(a.acceleration.x * a.acceleration.x + a.acceleration.y * a.acceleration.y +
                 a.acceleration.z * a.acceleration.z);
    delay(10);
  }
  float rest = sum / 20;
  bool gravityOk = rest > 8.3f && rest < 11.3f;
  Serial.println("   >> Shake the board. 10 s. Type 's' to skip.");
  float peak = 0;
  uint32_t t0 = millis();
  while (millis() - t0 < 10000 && peak < 20) {
    if (userSkipped()) break;
    imu.getEvent(&a, &g, &t);
    float m = sqrtf(a.acceleration.x * a.acceleration.x + a.acceleration.y * a.acceleration.y +
                    a.acceleration.z * a.acceleration.z);
    peak = max(peak, m);
    delay(5);
  }
  char b[96];
  snprintf(b, sizeof(b), "at rest %.1f m/s2 (want ~9.8), shake peak %.1f m/s2 (want >20)", rest, peak);
  g_note = b;
  if (!gravityOk) return R_FAIL;
  return peak >= 20 ? R_PASS : R_SKIP;
}

// 7. Mics: both channels alive
static Result testMics() {
  if (!g_i2sOk) { g_note = "I2S driver failed to start"; return R_FAIL; }
  const int n = SAMPLE_RATE / 2;  // 0.5 s
  float *c0 = (float *)ps_malloc(n * sizeof(float)), *c1 = (float *)ps_malloc(n * sizeof(float));
  if (!c0 || !c1 || !recordFrames(c0, c1, n)) {
    free(c0); free(c1);
    g_note = "no data from mics (check D9 BCLK, D10 WS, D11 DATA)";
    return R_FAIL;
  }
  float d0 = rmsDbfs(c0, n), d1 = rmsDbfs(c1, n);
  free(c0); free(c1);
  // A live SPH0645 in a quiet room is roughly -70..-40 dBFS. Dead = silence (< -100) or stuck at full scale.
  bool ok0 = d0 > -100 && d0 < -3, ok1 = d1 > -100 && d1 < -3;
  char b[96];
  snprintf(b, sizeof(b), "slot0 %.0f dBFS %s, slot1 %.0f dBFS %s", d0, ok0 ? "ok" : "DEAD", d1, ok1 ? "ok" : "DEAD");
  g_note = b;
  return (ok0 && ok1) ? R_PASS : R_FAIL;
}

// 8. Speaker -> mic loopback (tests amp, speaker and mics together)
static Result testLoopback() {
  if (!g_i2sOk) { g_note = "I2S driver failed to start"; return R_FAIL; }
  const int n = SAMPLE_RATE / 2;
  float *c0 = (float *)ps_malloc(n * sizeof(float)), *c1 = (float *)ps_malloc(n * sizeof(float));
  if (!c0 || !c1) { free(c0); free(c1); g_note = "out of memory"; return R_FAIL; }
  Serial.println("   >> You should hear a 1 kHz beep now.");
  playTone(1000, 1200, 6000);
  delay(150);
  bool got = recordFrames(c0, c1, n);
  while (!g_toneDone) delay(10);
  if (!got) { free(c0); free(c1); g_note = "mic read failed"; return R_FAIL; }
  float r0 = goertzel(c0, n, 1000) / (goertzel(c0, n, 1700) + 1e-3f);
  float r1 = goertzel(c1, n, 1000) / (goertzel(c1, n, 1700) + 1e-3f);
  free(c0); free(c1);
  char b[96];
  snprintf(b, sizeof(b), "1 kHz vs background: slot0 x%.0f, slot1 x%.0f (want > x10)", r0, r1);
  g_note = b;
  return (r0 > 10 || r1 > 10) ? R_PASS : R_FAIL;
}

// 9. Battery gauge
static Result testBattery() {
  bool encoderAt36 = g_encoderOk && g_encoderAddr == ADDR_GAUGE_MAX;
  if (!encoderAt36 && i2cPresent(ADDR_GAUGE_MAX)) {
    // MAX17048: VCELL register 0x02, 78.125 uV per bit
    Wire.beginTransmission(ADDR_GAUGE_MAX);
    Wire.write(0x02);
    Wire.endTransmission(false);
    if (Wire.requestFrom((int)ADDR_GAUGE_MAX, 2) == 2) {
      uint16_t raw = (Wire.read() << 8) | Wire.read();
      float v = raw * 78.125e-6f;
      char b[96];
      snprintf(b, sizeof(b), "MAX17048 gauge: %.2f V", v);
      g_note = b;
      if (v < 2.5f) { g_note += " (battery not plugged in?)"; return R_SKIP; }
      return (v >= 3.0f && v <= 4.35f) ? R_PASS : R_FAIL;
    }
  }
  if (encoderAt36) {
    g_note = "encoder is at 0x36, same as the gauge: solder the encoder A0 jumper";
    return R_SKIP;
  }
  if (i2cPresent(ADDR_GAUGE_LC)) { g_note = "LC709203F gauge found (voltage read not implemented)"; return R_PASS; }
  g_note = "no battery gauge found";
  return R_SKIP;
}

// 10. Wi-Fi scan
static Result testWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  int n = WiFi.scanNetworks();
  g_note = String(n < 0 ? 0 : n) + " networks";
  if (n > 0) g_note += ", strongest: " + WiFi.SSID(0) + " (" + WiFi.RSSI(0) + " dBm)";
  WiFi.scanDelete();
  WiFi.mode(WIFI_OFF);
  return n > 0 ? R_PASS : R_FAIL;
}

// ---------------------------------------------------------------- runner
static Test tests[] = {
  {"Board (CPU, flash, PSRAM)", testBoard, NOT_RUN, ""},
  {"I2C scan", testI2cScan, NOT_RUN, ""},
  {"NeoTrellis LEDs", testTrellisLeds, NOT_RUN, ""},
  {"NeoTrellis keys", testTrellisKeys, NOT_RUN, ""},
  {"Rotary encoder", testEncoder, NOT_RUN, ""},
  {"IMU LSM6DSOX", testImu, NOT_RUN, ""},
  {"Microphones", testMics, NOT_RUN, ""},
  {"Speaker -> mic loopback", testLoopback, NOT_RUN, ""},
  {"Battery", testBattery, NOT_RUN, ""},
  {"Wi-Fi", testWifi, NOT_RUN, ""},
};
static const int N_TESTS = sizeof(tests) / sizeof(tests[0]);

static void runTest(int i) {
  g_note = "";
  Serial.printf("\n[%d/%d] %s ...\n", i + 1, N_TESTS, tests[i].name);
  uint32_t t0 = millis();
  tests[i].result = tests[i].fn();
  tests[i].note = g_note;
  Serial.printf("   %s  (%lu ms)  %s\n", resultName(tests[i].result), (unsigned long)(millis() - t0), g_note.c_str());
}

static void printSummary() {
  int pass = 0, fail = 0, skip = 0;
  Serial.println("\n================ MusePal self-test summary ================");
  for (int i = 0; i < N_TESTS; i++) {
    Serial.printf(" %2d  %-26s %-5s %s\n", i + 1, tests[i].name, resultName(tests[i].result), tests[i].note.c_str());
    pass += tests[i].result == R_PASS; fail += tests[i].result == R_FAIL; skip += tests[i].result == R_SKIP;
  }
  Serial.printf("============ %d PASS, %d FAIL, %d SKIP ============\n", pass, fail, skip);
  Serial.println("SELFTEST DONE");
  Serial.println("Commands: a = run all, 1..10 = run one test, h = help");

  // Show results on the keys: key i = test i (green pass, red fail, yellow skip)
  if (g_trellisOk) {
    for (int i = 0; i < 16; i++) {
      uint32_t c = 0;
      if (i < N_TESTS) {
        Result r = tests[i].result;
        c = r == R_PASS ? rgb(0, 255, 0) : r == R_FAIL ? rgb(255, 0, 0) : r == R_SKIP ? rgb(255, 160, 0) : 0;
      }
      trellis.pixels.setPixelColor(i, c);
    }
    trellis.pixels.show();
  }
}

static void runAll() {
  for (int i = 0; i < N_TESTS; i++) runTest(i);
  printSummary();
}

static void initDevices() {
#ifdef PIN_I2C_POWER
  pinMode(PIN_I2C_POWER, OUTPUT);
  digitalWrite(PIN_I2C_POWER, HIGH);
  delay(20);
#endif
  Wire.begin();
  Wire.setClock(400000);

  g_trellisOk = trellis.begin(ADDR_TRELLIS);
  if (g_trellisOk) {
    trellis.pixels.setBrightness(40);  // ~15%: keeps current and heat low
    for (int i = 0; i < 16; i++) {
      trellis.activateKey(i, SEESAW_KEYPAD_EDGE_RISING, true);
      trellis.registerCallback(i, onKey);
    }
  }

  // Try 0x37 first (A0 soldered), then 0x36. A battery gauge at 0x36 is not a seesaw, so begin() fails on it.
  for (uint8_t addr : {ADDR_ENCODER, ADDR_ENCODER_ALT}) {
    if (i2cPresent(addr) && encoder.begin(addr)) {
      g_encoderOk = true;
      g_encoderAddr = addr;
      encoder.pinMode(ENCODER_SWITCH_PIN, INPUT_PULLUP);
      break;
    }
  }

  g_imuOk = imu.begin_I2C(ADDR_IMU) || imu.begin_I2C(ADDR_IMU_ALT);
  g_i2sOk = i2sInit();
}

void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 30000) delay(10);  // wait up to 30 s for the serial monitor
  delay(1500);
  Serial.println("\nMusePal hardware self-test v1.0");
  Serial.println("SELFTEST START");
  initDevices();
  runAll();
}

void loop() {
  if (!Serial.available()) { delay(20); return; }
  String cmd = Serial.readStringUntil('\n');
  cmd.trim();
  if (cmd == "a") { runAll(); return; }
  if (cmd == "h" || cmd.length() == 0) {
    Serial.println("a = run all, 1..10 = run one test, s = skip an interactive test");
    return;
  }
  int n = cmd.toInt();
  if (n >= 1 && n <= N_TESTS) { runTest(n - 1); printSummary(); }
}
