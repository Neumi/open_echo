#pragma once
// =====================================================================
// UNO R4 WiFi / UNO R4 Minima (Renesas RA4M1, Cortex-M4, 48 MHz)
// =====================================================================
// - One ping is sampled into RAM, then sent as one packet to Serial (and to the WiFi
//   client on the R4 WiFi). The R4 has 32 KB of RAM, so MAX_SAMPLES is 12000 here.
// - Sample timing comes from the CPU cycle counter (DWT->CYCCNT): sample i is converted at
//   t0 + i * 13 us * prescaler/16, exactly the Uno R3's sample period, so the interface's
//   depth scale stays the same. An interrupt can delay a single sample by a few us; the
//   schedule doesn't drift.
// - The ADC is set up by the core's analogRead() once, then triggered directly
//   (single conversion of A0, about 1 us). The R4's ADC has a 5 V (AVCC) reference
//   like the Uno R3, so the 8-bit values match.
// - The burst is generated on D9 (IO2) by writing the port register at cycle-counted
//   times with interrupts off (2N+1 edges, see hal_avr.h for why). Sampling pauses during
//   the burst; those samples are sent as 0xFF ("transmitting"), like the Uno R3 does above
//   ISR_BURST_MAX_FREQ.

#include <Arduino.h>
#include <SPI.h>
#include <EEPROM.h>

#define PIN_OUT4    2
#define PIN_BOOST   7
#define PIN_IO1     8
#define PIN_IO2     9
#define PIN_CS      10

#define PKT_HEADROOM 4          // room for a WebSocket frame header in front of each packet

static uint8_t  pkt[PKT_HEADROOM + 5 + MAX_SAMPLES + ECHO_TRAILER_SIZE + 1];
static uint16_t pktLen;         // bytes after the headroom
static CmdParser serialCmd;

static volatile uint8_t  detectedDepth;      // OUT_4 latch
static volatile uint16_t sampleIndex;
static volatile uint16_t depthDetectSample;

static uint32_t halfCycles;     // burst: CPU cycles per half-wave of the drive frequency

#if OE_WIFI
  static void wifiBegin();
  static void wifiPoll();
  static void wifiSendPacket(uint8_t *p, uint16_t n);   // needs PKT_HEADROOM bytes in front of p
#endif

// =====================================================================
// Packet output: build in pkt[], then send to every host
// =====================================================================
static inline void halPacketBegin() { pktLen = 0; }

static inline void halOut(uint8_t b) {
  if (pktLen < sizeof(pkt) - PKT_HEADROOM) pkt[PKT_HEADROOM + pktLen++] = b;
}

static void halPacketEnd() {
  if (Serial) Serial.write(pkt + PKT_HEADROOM, pktLen);
#if OE_WIFI
  wifiSendPacket(pkt + PKT_HEADROOM, pktLen);
#endif
  pktLen = 0;
}

static void halPoll() {
  while (Serial.available() > 0) parseCmdByte(serialCmd, (uint8_t)Serial.read());
#if OE_WIFI
  wifiPoll();
#endif
}

static void halPause(uint16_t ms, bool pinged) {
  const uint32_t start = millis();
  do {
    halPoll();
    if (singleShot && !pinged) break;
  } while (millis() - start < ms);
}

static inline void halDelayUs(uint16_t us) { delayMicroseconds(us); }

// Emulated EEPROM in the RA4M1's data flash
static void halLoadStored(Stored &st)       { EEPROM.get(0, st); }
static void halSaveStored(const Stored &st) { EEPROM.put(0, st); }

static void halStartNetwork() {
#if OE_WIFI
  wifiBegin();
#endif
}

// =====================================================================
// SPI
// =====================================================================
static const SPISettings TUSS_SPI(1000000, MSBFIRST, SPI_MODE1);

static inline void halCsLow()  { SPI.beginTransaction(TUSS_SPI); digitalWrite(PIN_CS, LOW); }
static inline void halCsHigh() { digitalWrite(PIN_CS, HIGH); SPI.endTransaction(); }
static inline uint8_t halSpiXfer(uint8_t b) { return SPI.transfer(b); }

// =====================================================================
// Cycle counter
// =====================================================================
static inline uint32_t cycles() { return DWT->CYCCNT; }
static inline void waitUntil(uint32_t t) { while ((int32_t)(DWT->CYCCNT - t) < 0) {} }

static bool cycleCounterInit() {
  CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
  DWT->CYCCNT = 0;
  DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
  const uint32_t a = DWT->CYCCNT;
  delayMicroseconds(10);
  return DWT->CYCCNT != a;
}

// Sample period in CPU cycles: 13 us * prescaler / 16, as on the Uno R3 (624 cycles at 48 MHz)
static inline uint32_t samplePeriodCycles() {
  return (uint32_t)((uint64_t)SystemCoreClock * 13u * S.adcPrescaler / 16000000u);
}

// =====================================================================
// IO2 (D9): direct port writes for the burst
// =====================================================================
// PCNTR3 of the pin's port: one bit sets the pin, the bit 16 places higher clears it.
// Which half sets and which clears is checked once at start-up (io2Init), so a mix-up
// can't produce a wrong burst; if the check fails, digitalWrite() is used (slower, fine
// up to about 100 kHz).
static volatile uint32_t *io2Reg;
static uint32_t io2Set, io2Clr;
static bool io2Fast;

static inline void io2Write(uint32_t v) {
  if (io2Fast) *io2Reg = v;
  else digitalWrite(PIN_IO2, v == io2Set ? HIGH : LOW);
}

static void io2Init() {
  pinMode(PIN_IO2, OUTPUT);
  digitalWrite(PIN_IO2, HIGH);
  const uint32_t pin  = (uint32_t)digitalPinToBspPin(PIN_IO2);
  const uint32_t port = (pin >> 8) & 0xFF, bit = pin & 0xFF;
  const uintptr_t stride = (uintptr_t)R_PORT1 - (uintptr_t)R_PORT0;
  R_PORT0_Type *p = (R_PORT0_Type *)((uintptr_t)R_PORT0 + port * stride);
  io2Reg = (volatile uint32_t *)&p->PCNTR3;
  io2Set = 1UL << bit;
  io2Clr = 1UL << (bit + 16);
  io2Fast = true;
  for (uint8_t attempt = 0; attempt < 2; attempt++) {
    *io2Reg = io2Clr;
    delayMicroseconds(2);
    const bool low = digitalRead(PIN_IO2) == LOW;
    *io2Reg = io2Set;
    delayMicroseconds(2);
    const bool high = digitalRead(PIN_IO2) == HIGH;
    if (low && high) return;
    const uint32_t t = io2Set; io2Set = io2Clr; io2Clr = t;    // other way round?
  }
  io2Fast = false;
  digitalWrite(PIN_IO2, HIGH);
}

static void halApplyDrive() {
  halfCycles = (SystemCoreClock + S.driveFreq) / (2UL * S.driveFreq);   // rounded
}

// Burst with interrupts off: 2N+1 edges starting with the falling one, then IO2 back high
// half a period after the last edge (after the end of the burst, ignored by the chip).
// Returns the cycle count of the first edge (= time zero of the ping).
static uint32_t burst() {
  const uint32_t half = halfCycles;
  uint16_t edges = 2u * S.burstPulses + 1u;
  uint32_t v = io2Clr;
  const uint32_t flip = io2Clr ^ io2Set;
  const uint32_t primask = __get_PRIMASK();
  __disable_irq();
  uint32_t t = cycles() + 32;
  const uint32_t t0 = t;
  while (edges--) {
    waitUntil(t);
    io2Write(v);
    v ^= flip;
    t += half;
  }
  waitUntil(t);
  io2Write(io2Set);
  __set_PRIMASK(primask);
  return t0;
}

static void out4Isr() {
  if (!detectedDepth) {
    depthDetectSample = sampleIndex;
    detectedDepth = 1;
  }
}

// =====================================================================
// ADC
// =====================================================================
#define ADC_ADST 0x8000u

static uint8_t adcCh = 9;       // A0 = P014 = AN009 on the RA4M1 (checked at start-up)
static uint8_t adcShift = 6;    // 14-bit result -> 8 bit
static bool    adcLeft;

static void adcInit() {
  analogReadResolution(10);     // halAdc10() readings
  // The first analogRead() opens the ADC and selects A0's channel: read which one it is,
  // and the result format, from the registers.
  (void)analogRead(A0);
  const uint32_t mask = R_ADC0->ADANSA[0] | ((uint32_t)R_ADC0->ADANSA[1] << 16);
  if (mask) adcCh = (uint8_t)__builtin_ctz(mask);
  const uint16_t er = R_ADC0->ADCER;
  static const uint8_t bits[4] = { 12, 10, 8, 14 };   // ADCER.ADPRC
  adcShift = bits[(er >> 1) & 3] - 8;
  adcLeft  = er & 0x8000u;                            // ADCER.ADRFMT: left-aligned
  (void)analogRead(A1);
  (void)analogRead(A2);
}

static inline void adcSelectEcho() {
  R_ADC0->ADANSA[0] = adcCh < 16 ? (uint16_t)(1u << adcCh) : 0;
  R_ADC0->ADANSA[1] = adcCh < 16 ? 0 : (uint16_t)(1u << (adcCh - 16));
}

static inline uint8_t adcSample() {
  R_ADC0->ADCSR |= ADC_ADST;                          // one scan of A0
  for (uint16_t guard = 1000; (R_ADC0->ADCSR & ADC_ADST) && guard; guard--) {}
  const uint16_t raw = R_ADC0->ADDR[adcCh];
  const uint16_t v = adcLeft ? (raw >> 8) : (raw >> adcShift);
  return v > 255 ? 255 : (uint8_t)v;
}

// 10-bit reading of A1 / A2 through the core (AVCC = 5 V reference, as on the Uno R3)
static uint16_t halAdc10(uint8_t ch) {
  return (uint16_t)analogRead(ch == 1 ? A1 : A2);
}

// The real 5 V (AVCC0) in 10 mV, the way the R4 core's analogReference() does it: the board
// has a divider from 5 V on an internal ADC pin (AVCC_MEASURE_PIN), read against the RA4M1's
// 1.43 V internal reference. Switching the reference reopens the ADC; the analogRead(A1) at
// the end leaves it set up as adcInit() did (doPing() then selects A0 again).
static uint16_t halVccX100() {
#if defined(AVCC_MEASURE_PIN) && defined(AVCC_MULTIPLY_FACTOR) && defined(AR_INTERNAL_VOLTAGE)
  analogReference(AR_INTERNAL);
  delayMicroseconds(5);
  analogReadResolution(14);
  (void)analogRead(AVCC_MEASURE_PIN);
  uint32_t sum = 0;
  for (uint8_t k = 0; k < 8; k++) sum += analogRead(AVCC_MEASURE_PIN);
  analogReadResolution(10);
  analogReference(AR_DEFAULT);
  (void)analogRead(A1);
  return (uint16_t)lroundf(sum * (AR_INTERNAL_VOLTAGE * AVCC_MULTIPLY_FACTOR * 100.0f / 8.0f / 16384.0f));
#else
  return 0;
#endif
}

// =====================================================================
// One ping: burst, samples into RAM, then one packet
// =====================================================================
static void doPing() {
  const uint8_t status = checkStatus();
  uint16_t vdrvX100;
  int16_t  tempX100;
  readSlowInputs(vdrvX100, tempX100);

  const uint16_t n  = S.numSamples;
  const uint16_t bz = S.blindzone;
  const uint8_t  thr = S.swThreshold;
  const uint32_t per = samplePeriodCycles();
  uint8_t  maxV = 0;
  uint16_t maxI = DEPTH_NONE;
  uint16_t swI  = DEPTH_NONE;

  txBegin(PKT_ECHO, n + ECHO_TRAILER_SIZE);
  uint8_t cs = txChk;
  uint8_t *buf = pkt + PKT_HEADROOM + pktLen;
  adcSelectEcho();

  detectedDepth = 1;                   // ignore OUT_4 edges until the blind zone ends
  depthDetectSample = DEPTH_NONE;

  tussWrite(0x1B, 0x01);               // start time-of-flight (also clears VDRV_TRIGGER, see datasheet 7.3.1)
  const uint32_t t0 = burst();

  // samples that fell into the burst: placeholder 0xFF ("transmitting")
  uint32_t fill = (cycles() - t0 + per - 1) / per;
  if (fill > n) fill = n;
  uint16_t i = 0;
  for (; i < fill; i++) { buf[i] = 0xFF; cs ^= 0xFF; }
  if (bz < i) detectedDepth = 0;       // blind zone already over

  for (; i < n; i++) {
    waitUntil(t0 + (uint32_t)i * per);
    sampleIndex = i;
    const uint8_t v = adcSample();
    buf[i] = v;
    cs ^= v;
    if (i >= bz) {
      if (i == bz) detectedDepth = 0;  // arm OUT_4 detection
      if (v > maxV) { maxV = v; maxI = i; }
      if (swI == DEPTH_NONE && v >= thr) swI = i;
    }
  }
  pktLen += n;

  tussWrite(0x1B, 0x02);               // stop time-of-flight, VDRV_TRIGGER: recharge during the pause

  uint16_t depth;
  switch (S.depthMode) {
    case DEPTH_MODE_MAX: depth = maxI; break;
    case DEPTH_MODE_SW:  depth = swI;  break;
    default:
      noInterrupts(); depth = depthDetectSample; interrupts();
  }

  txChk = cs;
  sendEchoTrailer(depth, tempX100, vdrvX100, status);
}

// =====================================================================
// setup
// =====================================================================
static void halInit() {
  Serial.begin(UART_BAUD);
  const bool cyc = cycleCounterInit();

  pinMode(PIN_CS, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  SPI.begin();

  // Boost converter enable (D7). Started first so VPWR has settled before the chip
  // check and the first burst (the LM2733 has no soft-start: ~2 ms inrush).
  pinMode(PIN_BOOST, OUTPUT);
#if BOOST_ENABLE
  digitalWrite(PIN_BOOST, HIGH);
  delay(20);
#else
  digitalWrite(PIN_BOOST, LOW);
#endif

  pinMode(PIN_IO1, OUTPUT);
  digitalWrite(PIN_IO1, HIGH);         // IO1 high
  io2Init();                           // IO2 idle high

  pinMode(PIN_OUT4, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_OUT4), out4Isr, RISING);

  adcInit();

  if (!cyc) sendTextP(OE_FSTR("ERR CPU cycle counter not running: sample timing is wrong"));
  if (!io2Fast) sendTextP(OE_FSTR("WARN IO2 (D9) uses digitalWrite: the burst is only exact up to about 100 kHz"));
}

#if OE_WIFI
  #include "wifi_r4.h"
#endif
