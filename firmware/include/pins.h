// MusePal pin map. Must match en/MusePal_Wiring_Guide.md Section 3.
#pragma once

// I2S OUT: MAX98357A amp
#define PIN_AMP_BCLK  5   // D5
#define PIN_AMP_WS    6   // D6 (LRC)
#define PIN_AMP_DATA  12  // D12 (DIN)

// I2S IN: 2x SPH0645 (shared lines, SEL picks L/R)
#define PIN_MIC_BCLK  9   // D9
#define PIN_MIC_WS    10  // D10 (LRCL)
#define PIN_MIC_DATA  11  // D11 (DOUT)

// Optional: NeoTrellis INT pad -> A0
#define PIN_TRELLIS_INT 18

// I2C addresses
#define ADDR_TRELLIS      0x2E
#define ADDR_ENCODER      0x37   // after soldering A0; firmware also tries 0x36
#define ADDR_ENCODER_ALT  0x36
#define ADDR_IMU          0x6A
#define ADDR_IMU_ALT      0x6B
#define ADDR_GAUGE_MAX    0x36   // MAX17048 battery gauge (newer Feathers)
#define ADDR_GAUGE_LC     0x0B   // LC709203F battery gauge (older Feathers)

#define ENCODER_SWITCH_PIN 24    // seesaw pin for the encoder push button

#define SAMPLE_RATE 16000
