// =====================================================================
// Open Echo firmware v3.2 -- Uno R3, UNO R4 WiFi or UNO R4 Minima + TUSS4470 shield
// =====================================================================
//
// Same serial protocol (v3), settings and behaviour as ../TUSS4470_arduino, on three boards.
// The board is picked when compiling (Arduino IDE: Tools -> Board):
//
//   Uno R3 (ATmega328P)  hal_avr.h  identical to ../TUSS4470_arduino: samples streamed over
//                                   the UART while they are converted, hardware-timed ADC.
//   UNO R4 Minima        hal_r4.h   RA4M1 at 48 MHz. One ping is sampled into RAM (timed by
//                                   the CPU cycle counter), then sent over Serial.
//   UNO R4 WiFi          hal_r4.h   as the Minima, plus wifi_r4.h: the board opens a WiFi
//                        wifi_r4.h  access point and answers like open_echo_bridge.py, so
//                                   the interface connects to it over WiFi (bridge address
//                                   192.168.4.1). Serial keeps working at the same time.
//
// Commands from Serial and WiFi are both accepted; every reply and every ping goes to both.
//
// Pins (all boards): D10 = TUSS CS    D11 = MOSI    D12 = MISO    D13 = SCK
//                    D8  = IO1        D9  = IO2 (burst output)
//                    D2  = OUT_4 threshold comparator (interrupt)
//                    A0  = echo envelope (VOUT)
//                    A1  = VDRV monitor (divider, see settings.h)   A2 = NTC temperature
//                    D7  = boost converter enable (shield v3.2)

#include "settings.h"
#include "protocol.h"
#include <string.h>
#include <math.h>

#ifndef FW_VERSION
#error "settings.h not found or incomplete - add it as a tab in this sketch"
#endif

// ---------------------- board ----------------------
#if defined(ARDUINO_ARCH_AVR)
  #if !defined(__AVR_ATmega328P__)
    #error "On AVR this firmware runs on the Arduino Uno R3 (ATmega328P) only"
  #endif
  #define OE_AVR 1
  #define BOARD_NAME "Uno R3"
#elif defined(ARDUINO_UNOR4_WIFI)
  #define OE_R4 1
  #define BOARD_NAME "UNO R4 WiFi"
  #if WIFI_ENABLE
    #define OE_WIFI 1
  #endif
#elif defined(ARDUINO_UNOR4_MINIMA)
  #define OE_R4 1
  #define BOARD_NAME "UNO R4 Minima"
#else
  #error "Unsupported board: pick Arduino Uno (R3), UNO R4 WiFi or UNO R4 Minima under Tools -> Board"
#endif

// Constant strings: in flash on the AVR (PROGMEM), plain pointers on the R4.
#if OE_AVR
  #include <avr/pgmspace.h>
  #define OE_FSTR(s)       PSTR(s)
  #define OE_FREAD(p)      pgm_read_byte(p)
  #define OE_FSTRLEN(s)    strlen_P(s)
  #define OE_FMEMCPY       memcpy_P
  #define OE_FLASH_CONST   PROGMEM
#else
  #define OE_FSTR(s)       (s)
  #define OE_FREAD(p)      (*(const uint8_t *)(p))
  #define OE_FSTRLEN(s)    strlen(s)
  #define OE_FMEMCPY       memcpy
  #define OE_FLASH_CONST
#endif
typedef const char *OE_FPTR;

static_assert(MAX_SAMPLES <= 65000U, "MAX_SAMPLES must fit in 16 bits");
static_assert(DEFAULT_BLINDZONE < DEFAULT_NUM_SAMPLES, "blind zone must be inside the ping");
static_assert(DEFAULT_NUM_SAMPLES <= MAX_SAMPLES, "DEFAULT_NUM_SAMPLES is above MAX_SAMPLES for this board");

// ---------------------- settings ----------------------
// Field order is part of the protocol (PKT_SETTINGS) -- keep in sync with the interface.
struct __attribute__((packed)) Settings {
  uint16_t numSamples;
  uint16_t blindzone;
  uint32_t driveFreq;
  uint16_t pingIntervalMs;
  uint8_t  burstPulses;
  uint8_t  depthMode;
  uint8_t  swThreshold;
  uint8_t  tussThreshold;
  uint8_t  bpfReg;
  uint8_t  lnaGain;
  uint8_t  vdrvReg;
  uint8_t  adcPrescaler;
  uint8_t  streaming;
  // protocol v3
  uint8_t  bpf2Reg;
  uint8_t  logampReg;
  uint8_t  devCtrl2;
  uint8_t  vdrvWaitMs;
};
static_assert(sizeof(Settings) == SETTINGS_SIZE, "Settings layout changed - update protocol.h and the interface");

static const Settings DEFAULTS OE_FLASH_CONST = {
  DEFAULT_NUM_SAMPLES, DEFAULT_BLINDZONE, DEFAULT_DRIVE_FREQ, DEFAULT_PING_INTERVAL_MS,
  DEFAULT_BURST_PULSES, DEFAULT_DEPTH_MODE, DEFAULT_SW_THRESHOLD, DEFAULT_TUSS_THRESHOLD,
  DEFAULT_BPF_REG, DEFAULT_LNA_GAIN, DEFAULT_VDRV_REG, DEFAULT_ADC_PRESCALER, DEFAULT_STREAMING,
  DEFAULT_BPF2_REG, DEFAULT_LOGAMP_REG, DEFAULT_DEV_CTRL2, DEFAULT_VDRV_WAIT_MS
};

static Settings S;            // active settings

#define EE_MAGIC 0x4F45       // "OE"
struct __attribute__((packed)) Stored {
  uint16_t magic;
  uint8_t  version;
  Settings s;
  uint8_t  chk;
};

// Command parser state, one per input (Serial, WiFi), so bytes from two hosts never mix.
struct CmdParser {
  uint8_t  state, type, pos, chk;
  uint16_t len;
  uint8_t  payload[MAX_CMD_PAYLOAD];
};

static uint8_t  txChk;
static uint16_t pingSeq;
static uint8_t  singleShot;

// ---------------------- used by the board files ----------------------
static void txBegin(uint8_t type, uint16_t len);
static void txByte(uint8_t b);
static void tx16(uint16_t w);
static void txEnd();
static void sendTextP(OE_FPTR s);
static void tussWrite(uint8_t addr, uint8_t v);
static uint8_t tussRead(uint8_t addr);
static uint8_t checkStatus();
static void readSlowInputs(uint16_t &vdrvX100, int16_t &tempX100);
static void reportVref();
static void sendEchoTrailer(uint16_t depth, int16_t tempX100, uint16_t vdrvX100, uint8_t status);
static void parseCmdByte(CmdParser &p, uint8_t b);
static void sendBanner();
static void checkChip();

// Each board file provides:
//   halInit()                  pins, serial, SPI, ADC, boost converter
//   halStartNetwork()          WiFi (R4 WiFi), else nothing
//   halPacketBegin/Out/End     packet output (AVR: straight to the UART; R4: buffer, then Serial + WiFi)
//   halCsLow/High, halSpiXfer  TUSS4470 SPI
//   halApplyDrive()            recompute burst timing from S.driveFreq / S.burstPulses
//   halAdc10(ch)               10-bit reading of A1 or A2, AVcc (5 V) reference
//   halVccX100()               the board's real 5 V (= ADC reference) in 10 mV, 0 = can't measure
//   halDelayUs(us)
//   halLoadStored/SaveStored   EEPROM
//   halPoll()                  feed received command bytes to parseCmdByte (+ WiFi housekeeping)
//   halPause(ms, pinged)       pause between pings, answering commands
//   doPing()                   one ping: burst, samples, PKT_ECHO
#if OE_AVR
  #include "hal_avr.h"
#else
  #include "hal_r4.h"
#endif

// =====================================================================
// Packets
// =====================================================================
static void txByte(uint8_t b) { halOut(b); txChk ^= b; }
static void tx16(uint16_t w)  { txByte(w & 0xFF); txByte(w >> 8); }

static void txBegin(uint8_t type, uint16_t len) {
  halPacketBegin();
  halOut(SYNC1);
  halOut(SYNC2);
  txChk = 0;
  txByte(type);
  tx16(len);
}

static void txEnd() {
  halOut(txChk);
  halPacketEnd();
}

static void sendTextP(OE_FPTR s) {
  uint16_t n = OE_FSTRLEN(s);
  txBegin(PKT_TEXT, n);
  while (n--) txByte(OE_FREAD(s++));
  txEnd();
}

// "<prefix>0xAB<suffix>" -- for messages that carry a register value
static void sendTextHexP(OE_FPTR prefix, uint8_t v, OE_FPTR suffix) {
  static const char hexd[] OE_FLASH_CONST = "0123456789ABCDEF";
  uint16_t n = OE_FSTRLEN(prefix) + 4 + OE_FSTRLEN(suffix);
  txBegin(PKT_TEXT, n);
  while (OE_FREAD(prefix)) txByte(OE_FREAD(prefix++));
  txByte('0'); txByte('x');
  txByte(OE_FREAD(&hexd[v >> 4])); txByte(OE_FREAD(&hexd[v & 15]));
  while (OE_FREAD(suffix)) txByte(OE_FREAD(suffix++));
  txEnd();
}

static void sendSettings() {
  txBegin(PKT_SETTINGS, 1 + sizeof(Settings));
  txByte(PROTO_VERSION);
  const uint8_t *p = (const uint8_t *)&S;
  for (uint8_t i = 0; i < sizeof(Settings); i++) txByte(p[i]);
  txEnd();
}

static void sendEchoTrailer(uint16_t depth, int16_t tempX100, uint16_t vdrvX100, uint8_t status) {
  tx16(depth);
  tx16((uint16_t)tempX100);
  tx16(vdrvX100);
  tx16(pingSeq++);
  txByte(S.adcPrescaler);
  txByte(status);
  txEnd();
}

static void sendBanner() {
  sendTextP(OE_FSTR("Open Echo firmware " FW_VERSION " (" BOARD_NAME ")"));
}

// =====================================================================
// TUSS4470 over SPI (mode 1, MSB first, 1 MHz)
// =====================================================================
static uint8_t parity16(uint16_t v) {
  uint8_t ones = 0;
  while (v) { ones += v & 1; v >>= 1; }
  return (ones + 1) & 1;                                   // odd parity
}

static uint8_t tussXfer(uint8_t b0, uint8_t b1) {
  b0 |= parity16(((uint16_t)b0 << 8) | b1);
  halCsLow();
  halSpiXfer(b0);
  uint8_t r = halSpiXfer(b1);
  halCsHigh();
  return r;
}

static void    tussWrite(uint8_t addr, uint8_t v) { tussXfer((addr & 0x3F) << 1, v); }
static uint8_t tussRead(uint8_t addr)             { return tussXfer(0x80 | ((addr & 0x3F) << 1), 0); }

static void sendReg(uint8_t addr) {
  uint8_t v = tussRead(addr);
  txBegin(PKT_REG, 2);
  txByte(addr);
  txByte(v);
  txEnd();
}

static void applyTuss() {
  tussWrite(0x10, S.bpfReg);         // BPF_CONFIG_1: band-pass centre frequency
  tussWrite(0x11, S.bpf2Reg);        // BPF_CONFIG_2: filter Q, centre trim
  tussWrite(0x12, S.logampReg);      // DEV_CTRL_1: log-amp slope / intercept
  tussWrite(0x13, (S.devCtrl2 & 0xC4) | (S.lnaGain & 0x03)); // DEV_CTRL_2: VOUT scale, LNA gain
  tussWrite(0x16, S.vdrvReg);        // VDRV_CTRL
  tussWrite(0x1B, 0x02);             // TOF_CONFIG: idle, VDRV_TRIGGER = charge (matters with "quiet listening")
  tussWrite(0x17, S.tussThreshold);  // ECHO_INT_CONFIG: threshold comparator on OUT_4
  tussWrite(0x1A, S.burstPulses);    // BURST_PULSE: pulses per burst
}

// DEVICE_ID must read 0xB9: tells a missing or unpowered chip / broken SPI apart from a quiet transducer
static void checkChip() {
  const uint8_t id = tussRead(0x1D), rev = tussRead(0x1E);
  if (id == 0xB9) sendTextHexP(OE_FSTR("TUSS4470 found, revision "), rev, OE_FSTR(""));
  else sendTextHexP(OE_FSTR("ERR TUSS4470 not found: DEVICE_ID reads "), id,
                    OE_FSTR(" instead of 0xB9. Check the shield's power (VPWR, VDD) and the SPI wiring."));
}

// =====================================================================
// Settings: get / set with validation, EEPROM
// =====================================================================
static void applyDrive() { halApplyDrive(); }

static uint32_t getParam(const Settings &s, uint8_t id) {
  switch (id) {
    case P_NUM_SAMPLES:    return s.numSamples;
    case P_BLINDZONE:      return s.blindzone;
    case P_DEPTH_MODE:     return s.depthMode;
    case P_SW_THRESHOLD:   return s.swThreshold;
    case P_TUSS_THRESHOLD: return s.tussThreshold;
    case P_BPF:            return s.bpfReg;
    case P_LNA_GAIN:       return s.lnaGain;
    case P_DRIVE_FREQ:     return s.driveFreq;
    case P_BURST_PULSES:   return s.burstPulses;
    case P_ADC_PRESCALER:  return s.adcPrescaler;
    case P_PING_INTERVAL:  return s.pingIntervalMs;
    case P_STREAMING:      return s.streaming;
    case P_VDRV:           return s.vdrvReg;
    case P_BPF2:           return s.bpf2Reg;
    case P_LOGAMP:         return s.logampReg;
    case P_DEV_CTRL2:      return s.devCtrl2;
    case P_VDRV_WAIT:      return s.vdrvWaitMs;
  }
  return 0;
}

// Returns nullptr on success, or an error message.
static OE_FPTR setParam(uint8_t id, uint32_t v) {
  switch (id) {
    case P_NUM_SAMPLES:
      if (v < MIN_SAMPLES || v > MAX_SAMPLES) return OE_FSTR("ERR num_samples out of range for this board");
      S.numSamples = v;
      if (S.blindzone >= v) S.blindzone = v - 1;
      return nullptr;
    case P_BLINDZONE:
      if (v >= S.numSamples) return OE_FSTR("ERR blindzone must be < num_samples");
      S.blindzone = v;
      return nullptr;
    case P_DEPTH_MODE:
      if (v > DEPTH_MODE_SW) return OE_FSTR("ERR unknown depth mode");
      S.depthMode = v;
      return nullptr;
    case P_SW_THRESHOLD:
      if (v > 255) return OE_FSTR("ERR sw_threshold must be 0-255");
      S.swThreshold = v;
      return nullptr;
    case P_TUSS_THRESHOLD:
      if (v > 255) return OE_FSTR("ERR tuss_threshold must be 0-255");
      S.tussThreshold = v;
      return nullptr;
    case P_BPF:
      if (v > 255) return OE_FSTR("ERR bpf must be 0-255");
      S.bpfReg = v;
      return nullptr;
    case P_LNA_GAIN:
      if (v > 3) return OE_FSTR("ERR lna_gain must be 0-3");
      S.lnaGain = v;
      return nullptr;
    case P_DRIVE_FREQ:
      if (v < MIN_DRIVE_FREQ || v > MAX_DRIVE_FREQ) return OE_FSTR("ERR drive_freq out of range");
      S.driveFreq = v;
      applyDrive();
      return nullptr;
    case P_BURST_PULSES:
      if (v < 1 || v > MAX_BURST_PULSES) return OE_FSTR("ERR burst_pulses out of range");
      S.burstPulses = v;
      applyDrive();
      return nullptr;
    case P_ADC_PRESCALER:
      if (v != 16 && v != 32 && v != 64 && v != 128) return OE_FSTR("ERR adc_prescaler must be 16/32/64/128");
      S.adcPrescaler = v;
      return nullptr;
    case P_PING_INTERVAL:
      if (v > MAX_PING_INTERVAL_MS) return OE_FSTR("ERR ping_interval out of range");
      S.pingIntervalMs = v;
      return nullptr;
    case P_STREAMING:
      if (v > 1) return OE_FSTR("ERR streaming must be 0/1");
      S.streaming = v;
      return nullptr;
    case P_VDRV:
      if (v > 127) return OE_FSTR("ERR vdrv must be 0-127 (bit 7 is reserved)");
      S.vdrvReg = v;
      return nullptr;
    case P_BPF2:
      if (v > 0x3F) return OE_FSTR("ERR bpf2 must be 0-0x3F");
      S.bpf2Reg = v;
      return nullptr;
    case P_LOGAMP:
      if (v > 255) return OE_FSTR("ERR logamp must be 0-255");
      S.logampReg = v;
      return nullptr;
    case P_DEV_CTRL2:
      if (v & ~0xC4UL) return OE_FSTR("ERR dev_ctrl2: only bits 7, 6 and 2 (LNA gain is separate)");
      S.devCtrl2 = v;
      return nullptr;
    case P_VDRV_WAIT:
      if (v > 200) return OE_FSTR("ERR vdrv_wait must be 0-200 ms");
      S.vdrvWaitMs = v;
      return nullptr;
  }
  return OE_FSTR("ERR unknown parameter");
}

static bool isTussParam(uint8_t id) {
  return id == P_TUSS_THRESHOLD || id == P_BPF || id == P_LNA_GAIN ||
         id == P_VDRV || id == P_BURST_PULSES || id == P_BPF2 || id == P_LOGAMP || id == P_DEV_CTRL2;
}

static uint8_t xorBytes(const uint8_t *p, uint8_t n) {
  uint8_t c = 0x5A;
  while (n--) c ^= *p++;
  return c;
}

static void loadDefaults() {
  OE_FMEMCPY(&S, &DEFAULTS, sizeof(Settings));
  applyDrive();
}

static bool loadSettings() {
  loadDefaults();
  Stored st;
  halLoadStored(st);
  if (st.magic != EE_MAGIC || st.version != PROTO_VERSION ||
      st.chk != xorBytes((const uint8_t *)&st.s, sizeof(Settings))) return false;
  // Copy through setParam so a corrupt or out-of-range value can't get in.
  for (uint8_t id = 0; id < P_COUNT; id++) setParam(id, getParam(st.s, id));
  return true;
}

static void saveSettings() {
  Stored st;
  st.magic = EE_MAGIC;
  st.version = PROTO_VERSION;
  st.s = S;
  st.chk = xorBytes((const uint8_t *)&st.s, sizeof(Settings));
  halSaveStored(st);
}

// =====================================================================
// Command handling (runs only between pings)
// =====================================================================
static void handleCommand(uint8_t type, const uint8_t *p, uint8_t len) {
  switch (type) {
    case CMD_GET_SETTINGS:
      sendSettings();
      break;

    case CMD_SET_PARAM: {
      if (len != 5) { sendTextP(OE_FSTR("ERR bad SET_PARAM length")); sendSettings(); break; }
      uint32_t v = (uint32_t)p[1] | ((uint32_t)p[2] << 8) | ((uint32_t)p[3] << 16) | ((uint32_t)p[4] << 24);
      OE_FPTR err = setParam(p[0], v);
      if (err) sendTextP(err);
      else if (isTussParam(p[0])) applyTuss();
      sendSettings();
      break;
    }

    case CMD_SAVE:
      saveSettings();
      sendTextP(OE_FSTR("Settings saved to EEPROM"));
      break;

    case CMD_DEFAULTS:
      loadDefaults();
      applyTuss();
      sendSettings();
      break;

    case CMD_PING_ONCE:
      singleShot = 1;
      break;

    case CMD_TUSS_WRITE:
      if (len != 2) { sendTextP(OE_FSTR("ERR bad TUSS_WRITE length")); break; }
      tussWrite(p[0], p[1]);
      sendReg(p[0]);
      break;

    case CMD_TUSS_READ:
      if (len != 1) { sendTextP(OE_FSTR("ERR bad TUSS_READ length")); break; }
      sendReg(p[0]);
      break;

    default:
      sendTextP(OE_FSTR("ERR unknown command"));
  }
}

static void parseCmdByte(CmdParser &c, uint8_t b) {
  switch (c.state) {
    case 0: if (b == SYNC1) c.state = 1; break;
    case 1: c.state = (b == SYNC2) ? 2 : (b == SYNC1 ? 1 : 0); break;
    case 2: c.type = b; c.chk = b; c.state = 3; break;
    case 3: c.len = b; c.chk ^= b; c.state = 4; break;
    case 4:
      c.len |= (uint16_t)b << 8;
      c.chk ^= b;
      c.pos = 0;
      c.state = (c.len > MAX_CMD_PAYLOAD) ? 0 : (c.len ? 5 : 6);
      break;
    case 5:
      c.payload[c.pos++] = b;
      c.chk ^= b;
      if (c.pos >= c.len) c.state = 6;
      break;
    case 6:
      c.state = 0;
      if (b == c.chk) handleCommand(c.type, c.payload, c.len);
      else sendTextP(OE_FSTR("ERR command checksum"));
      break;
  }
}

// =====================================================================
// Before each burst: TUSS4470 status, VDRV, temperature
// =====================================================================
// Optionally waits for VDRV to be charged, and reports changes as text messages
// (rate-limited, the echo trailer carries the status of every ping).
static uint8_t checkStatus() {
  static uint8_t lastFlt, vdrvLow, hold;
  const bool regulated = !(S.vdrvReg & 0x20);       // VDRV_READY means nothing with an external supply
  uint8_t st = tussRead(0x1C) & 0x0F;
  uint8_t flags = ST_VALID;
  if (regulated && S.vdrvWaitMs && !(st & 0x08)) {
    // about 120 us per poll (100 us + SPI read)
    for (uint16_t polls = S.vdrvWaitMs * 8; polls && !(st & 0x08); polls--) {
      halDelayUs(100);
      st = tussRead(0x1C) & 0x0F;
    }
    if (!(st & 0x08)) flags |= ST_WAIT_TIMEOUT;
  }
  if (hold) hold--;
  const uint8_t flt = st & 0x07;
  if (flt != lastFlt && !hold) {
    const uint8_t neu = flt & ~lastFlt;
    if (neu & 0x04) sendTextP(OE_FSTR("WARN TUSS4470: the burst had fewer pulses than set (PULSE_NUM_FLT)"));
    if (neu & 0x02) sendTextP(OE_FSTR("WARN TUSS4470: driver stuck during the burst (DRV_PULSE_FLT) - check IO2 and the drive frequency"));
    if (neu & 0x01) sendTextP(OE_FSTR("ERR TUSS4470: internal memory CRC error (EE_CRC_FLT)"));
    if (!flt) sendTextP(OE_FSTR("TUSS4470 faults cleared"));
    lastFlt = flt;
    hold = 100;
  }
  if (regulated && !(st & 0x08)) {
    if (!vdrvLow && !hold) {
      sendTextP(OE_FSTR("WARN VDRV was not fully charged before the burst: transmit level varies. Longer pause, 20 mA charge current or 'wait for charge' help"));
      hold = 100;
    }
    vdrvLow = 200;                                  // stays "low" until 200 pings in a row were charged
  } else if (vdrvLow) {
    vdrvLow--;
  }
  return flags | st;
}

// ADC reference (the board's 5 V) in 10 mV: measured every few pings with VCC_AUTO,
// else the fixed ADC_VREF_X100. The real 5 V differs from board to board (R4 on USB ~4.75 V, R3 up to 5.2 V).
static uint16_t vrefX100 = ADC_VREF_X100;

// "<prefix>4.62<suffix>" -- for messages that carry a voltage
static void sendTextX100P(OE_FPTR prefix, uint16_t v, OE_FPTR suffix) {
  char d[6];
  uint8_t k = 0;
  uint16_t ip = v / 100;
  if (ip >= 10) d[k++] = '0' + (ip / 10) % 10;
  d[k++] = '0' + ip % 10;
  d[k++] = '.';
  d[k++] = '0' + (v / 10) % 10;
  d[k++] = '0' + v % 10;
  uint16_t n = OE_FSTRLEN(prefix) + k + OE_FSTRLEN(suffix);
  txBegin(PKT_TEXT, n);
  while (OE_FREAD(prefix)) txByte(OE_FREAD(prefix++));
  for (uint8_t i = 0; i < k; i++) txByte(d[i]);
  while (OE_FREAD(suffix)) txByte(OE_FREAD(suffix++));
  txEnd();
}

static void updateVref() {
#if VCC_AUTO
  static bool warned;
  const uint32_t v = (uint32_t)halVccX100() * VCC_TRIM_X1000 / 1000UL;
  if (v >= 400 && v <= 560) {
    vrefX100 = (uint16_t)v;
  } else if (!warned) {
    warned = true;
    vrefX100 = ADC_VREF_X100;
    sendTextP(OE_FSTR("WARN could not measure the Arduino's 5 V supply: VDRV is calculated with ADC_VREF_X100 from settings.h"));
  }
#endif
}

// Startup / new client: say which reference the VDRV reading uses
static void reportVref() {
#if VCC_AUTO
  sendTextX100P(OE_FSTR("Arduino 5 V supply measured: "), vrefX100, OE_FSTR(" V (VDRV reading uses it)"));
#else
  sendTextX100P(OE_FSTR("VDRV reading assumes a "), vrefX100, OE_FSTR(" V supply (ADC_VREF_X100, VCC_AUTO is off)"));
#endif
}

static uint16_t readVdrvX100() {
#if VDRV_SENSE
  const uint32_t a = halAdc10(1);
  return (uint16_t)((a * vrefX100 * (VDRV_DIV_TOP_K + VDRV_DIV_BOTTOM_K) + 511UL * VDRV_DIV_BOTTOM_K)
                    / (1023UL * VDRV_DIV_BOTTOM_K));
#else
  return VDRV_NONE;
#endif
}

static int16_t readTempX100() {
#if NTC_SENSE
  const uint16_t a = halAdc10(2);
  if (a < 10 || a > 1013) return TEMP_NONE;           // open (no NTC) or shorted
  const float r = NTC_PULLUP_OHM * a / (1023.0f - a);
  const float t = 1.0f / (1.0f / 298.15f + logf(r / NTC_R25_OHM) / NTC_BETA) - 273.15f;
  if (t < -55.0f || t > 150.0f) return TEMP_NONE;
  return (int16_t)lroundf(t * 100.0f);
#else
  return TEMP_NONE;
#endif
}

// VDRV just before the burst (the charged level), temperature every few pings
static void readSlowInputs(uint16_t &vdrvX100, int16_t &tempX100) {
  static int16_t temp = TEMP_NONE;
  static uint8_t countdown;
  if (!countdown) { updateVref(); temp = readTempX100(); countdown = NTC_EVERY_PINGS; }
  vdrvX100 = readVdrvX100();
  countdown--;
  tempX100 = temp;
}

// =====================================================================
// setup / loop
// =====================================================================
void setup() {
  halInit();

  bool fromEeprom = loadSettings();
  applyTuss();

  sendBanner();
  updateVref();
  reportVref();
  if (!fromEeprom) sendTextP(OE_FSTR("Using default settings (nothing saved in EEPROM for this firmware version)"));
  checkChip();
  sendSettings();

  halStartNetwork();
}

void loop() {
  halPoll();

  bool pinged = false;
  if (S.streaming || singleShot) {
    singleShot = 0;
    doPing();
    pinged = true;
  }

  // Pause between pings, still answering commands. After a ping the full pause
  // is always kept, also when the next CMD_PING_ONCE is already waiting: the
  // VDRV capacitor then gets the same recharge time before every burst, so
  // host-timed pings (dual frequency) have a constant transmit level. Only an
  // idle sonar reacts to CMD_PING_ONCE straight away.
  halPause(S.pingIntervalMs, pinged);
}
