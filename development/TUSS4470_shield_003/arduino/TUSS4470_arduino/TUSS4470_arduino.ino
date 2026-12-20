// =====================================================================
// Open Echo firmware v3.2 -- Arduino Uno R3 (ATmega328P) + TUSS4470
// =====================================================================
//
// - Samples are streamed over the UART while they are converted: no sample
//   buffer, so the sample count is not limited by the 2 KB of RAM.
// - Bi-directional: the PC can read and change every setting at runtime
//   (see protocol.h) and store them in EEPROM.
// - Sampling is hardware-timed (free-running ADC, 13 us * prescaler/16).
//   Commands are received by a small interrupt-driven buffer and executed
//   only between pings, so they never disturb the sample timing.
//
// Pins (Uno):  D10 = PB2 = TUSS CS     D11 = MOSI   D12 = MISO   D13 = SCK
//              D8  = PB0 = IO1         D9  = PB1 = IO2 (Timer1 OC1A burst output)
//              D2  = PD2 = OUT_4 threshold comparator (INT0)
//              A0  = ADC0 echo envelope
//              A1  = VDRV monitor (divider, see settings.h)   A2 = NTC temperature
//              D7  = PD7 = boost converter enable (shield v3.2)

#include "settings.h"
#include "protocol.h"
#include <avr/io.h>
#include <avr/interrupt.h>
#include <avr/eeprom.h>
#include <avr/pgmspace.h>
#include <util/delay.h>
#include <string.h>
#include <math.h>

#ifndef FW_VERSION
#error "settings.h not found or incomplete - add it as a tab in this sketch"
#endif

// ---------------------- compile-time checks ----------------------
#define UBRR_VALUE ((F_CPU / 8UL / UART_BAUD) - 1)
static_assert(F_CPU == 16000000UL, "Timing assumes a 16 MHz Uno");
static_assert(F_CPU / 8UL / (UBRR_VALUE + 1) == UART_BAUD, "UART_BAUD is not exact at 16 MHz");
static_assert(UART_BAUD >= 800000UL, "UART_BAUD too slow to stream one byte per 13 us sample");
static_assert(MAX_SAMPLES <= 65000U, "MAX_SAMPLES must fit in 16 bits");
static_assert(DEFAULT_BLINDZONE < DEFAULT_NUM_SAMPLES, "blind zone must be inside the ping");
static_assert(MAX_DRIVE_FREQ <= F_CPU / 16, "Timer1 needs at least 8 cycles per half-wave");
static_assert(F_CPU / 2 / MIN_DRIVE_FREQ <= 65535UL, "MIN_DRIVE_FREQ too low for Timer1");

#define CS_LOW()  (PORTB &= ~_BV(PB2))
#define CS_HIGH() (PORTB |= _BV(PB2))

// ---------------------- settings ----------------------
// Field order is part of the protocol (PKT_SETTINGS) -- keep in sync with Python.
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
static_assert(sizeof(Settings) == SETTINGS_SIZE, "Settings layout changed - update protocol.h and Python");

static const Settings DEFAULTS PROGMEM = {
  DEFAULT_NUM_SAMPLES, DEFAULT_BLINDZONE, DEFAULT_DRIVE_FREQ, DEFAULT_PING_INTERVAL_MS,
  DEFAULT_BURST_PULSES, DEFAULT_DEPTH_MODE, DEFAULT_SW_THRESHOLD, DEFAULT_TUSS_THRESHOLD,
  DEFAULT_BPF_REG, DEFAULT_LNA_GAIN, DEFAULT_VDRV_REG, DEFAULT_ADC_PRESCALER, DEFAULT_STREAMING,
  DEFAULT_BPF2_REG, DEFAULT_LOGAMP_REG, DEFAULT_DEV_CTRL2, DEFAULT_VDRV_WAIT_MS
};

static Settings S;            // active settings
static uint16_t burstTop;     // Timer1 compare value for the drive frequency
static uint16_t burstLoops;   // interrupts-off burst: delay loop iterations
static uint16_t burstCycles;  // interrupts-off burst: CPU cycles from timer start to stop

#define EE_MAGIC 0x4F45       // "OE"
struct __attribute__((packed)) Stored {
  uint16_t magic;
  uint8_t  version;
  Settings s;
  uint8_t  chk;
};
static Stored EEMEM eeStored;

// ---------------------- ISR state ----------------------
static volatile uint8_t  togglesLeft;        // Timer1 burst
static volatile uint8_t  detectedDepth;      // INT0 latch
static volatile uint16_t sampleIndex;
static volatile uint16_t depthDetectSample;

#define RX_BUF_SIZE 64                       // power of two
static uint8_t rxBuf[RX_BUF_SIZE];
static volatile uint8_t rxHead;
static uint8_t rxTail;

static uint16_t pingSeq;
static uint8_t  singleShot;

// =====================================================================
// UART
// =====================================================================
static void uartInit() {
  UCSR0A = _BV(U2X0);
  UBRR0  = UBRR_VALUE;
  UCSR0C = _BV(UCSZ01) | _BV(UCSZ00);               // 8N1
  UCSR0B = _BV(TXEN0) | _BV(RXEN0) | _BV(RXCIE0);
}

static inline void uartPut(uint8_t b) {
  while (!(UCSR0A & _BV(UDRE0)));
  UDR0 = b;
}

ISR(USART_RX_vect) {
  uint8_t b = UDR0;
  uint8_t next = (rxHead + 1) & (RX_BUF_SIZE - 1);
  if (next != rxTail) {                             // drop byte if buffer is full
    rxBuf[rxHead] = b;
    rxHead = next;
  }
}

// ---------------------- packet TX ----------------------
static uint8_t txChk;

static inline void txByte(uint8_t b) { uartPut(b); txChk ^= b; }
static inline void tx16(uint16_t w)  { txByte(w & 0xFF); txByte(w >> 8); }

static void txBegin(uint8_t type, uint16_t len) {
  uartPut(SYNC1);
  uartPut(SYNC2);
  txChk = 0;
  txByte(type);
  tx16(len);
}

static inline void txEnd() { uartPut(txChk); }

static void sendTextP(PGM_P s) {
  uint16_t n = strlen_P(s);
  txBegin(PKT_TEXT, n);
  while (n--) txByte(pgm_read_byte(s++));
  txEnd();
}

// "<prefix>0xAB<suffix>" -- for messages that carry a register value
static void sendTextHexP(PGM_P prefix, uint8_t v, PGM_P suffix) {
  static const char hexd[] PROGMEM = "0123456789ABCDEF";
  uint16_t n = strlen_P(prefix) + 4 + strlen_P(suffix);
  txBegin(PKT_TEXT, n);
  while (pgm_read_byte(prefix)) txByte(pgm_read_byte(prefix++));
  txByte('0'); txByte('x');
  txByte(pgm_read_byte(&hexd[v >> 4])); txByte(pgm_read_byte(&hexd[v & 15]));
  while (pgm_read_byte(suffix)) txByte(pgm_read_byte(suffix++));
  txEnd();
}

static void sendSettings() {
  txBegin(PKT_SETTINGS, 1 + sizeof(Settings));
  txByte(PROTO_VERSION);
  const uint8_t *p = (const uint8_t *)&S;
  for (uint8_t i = 0; i < sizeof(Settings); i++) txByte(p[i]);
  txEnd();
}

// =====================================================================
// TUSS4470 over SPI (mode 1, MSB first, 1 MHz)
// =====================================================================
static void spiInit() {
  PORTB |= _BV(PB2);                                       // CS idle high
  DDRB  |= _BV(PB2) | _BV(PB3) | _BV(PB5);                 // CS, MOSI, SCK out
  SPCR   = _BV(SPE) | _BV(MSTR) | _BV(CPHA) | _BV(SPR0);   // CPOL=0, CPHA=1, f/16
}

static uint8_t spiXfer(uint8_t b) {
  SPDR = b;
  while (!(SPSR & _BV(SPIF)));
  return SPDR;
}

static uint8_t parity16(uint16_t v) {
  uint8_t ones = 0;
  while (v) { ones += v & 1; v >>= 1; }
  return (ones + 1) & 1;                                   // odd parity
}

static uint8_t tussXfer(uint8_t b0, uint8_t b1) {
  b0 |= parity16(((uint16_t)b0 << 8) | b1);
  CS_LOW();
  spiXfer(b0);
  uint8_t r = spiXfer(b1);
  CS_HIGH();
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

// Recompute burst timing. Called whenever drive frequency or pulse count change.
static void applyDrive() {
  // CPU cycles per half-wave (one OC1A toggle), rounded to the nearest achievable
  // frequency. Actual frequency = F_CPU / (2 * period).
  uint16_t period = (uint16_t)((F_CPU / 2UL + S.driveFreq / 2) / S.driveFreq);
  burstTop = period - 1;

  // Interrupts-off burst (burstSync): the timer is stopped 4*loops+1 cycles after
  // it starts. Aim halfway between toggle 2N+1 (last edge we want) and 2N+2.
  uint32_t target = (2UL * S.burstPulses + 1) * period + period / 2;
  uint16_t loops = (uint16_t)((target + 1) / 4);
  if (!loops) loops = 1;
  burstLoops  = loops;
  burstCycles = 4 * loops + 1;
}

// =====================================================================
// Transducer burst (Timer1 toggles OC1A = D9 = IO2)
// =====================================================================
static inline void stopTransducer() {
  TCCR1B = 0;
  TCCR1A = 0;
  TIMSK1 = 0;
}

// IO2 idles HIGH (datasheet 7.3.2: "IO2 is held high before burst enable to count the
// number of pulses correctly"). The TUSS4470 starts the burst on the first falling edge
// and counts falling-to-falling periods, so N pulses need N+1 falling edges = 2N+1
// toggles from high. The burst then ends by itself after BURST_PULSE pulses; with fewer
// edges it stays open, IO2 stops toggling and the chip reports DRV_PULSE_FLT (and
// PULSE_NUM_FLT) after the deglitch time. When the timer lets go of the pin it returns
// to PORTB = high; that rising edge comes after the end of the burst and is ignored.
#define BURST_TOGGLES(n) (2u * (n) + 1u)

// Stop Timer1 and force the OC1A output latch high, so the first toggle is the
// falling edge that starts the burst.
static void resetBurstOutput() {
  TCCR1B = 0;
  TIMSK1 = 0;
  TCNT1  = 0;
  TCCR1A = _BV(COM1A1) | _BV(COM1A0); // normal mode, "set OC1A on match"...
  TCCR1C = _BV(FOC1A);                // ...forced now -> OC1A = 1
}

// <= ISR_BURST_MAX_FREQ: count edges in an interrupt, sampling keeps running.
static void startTransducerBurst() {
  resetBurstOutput();
  togglesLeft = BURST_TOGGLES(S.burstPulses);
  OCR1A  = burstTop;
  TCCR1A = _BV(COM1A0);              // toggle OC1A on compare match
  TIFR1  = _BV(OCF1A);
  TIMSK1 = _BV(OCIE1A);
  TCCR1B = _BV(WGM12) | _BV(CS10);   // CTC, no prescaler -> start
}

ISR(TIMER1_COMPA_vect) {
  if (--togglesLeft == 0) stopTransducer();
}

// > ISR_BURST_MAX_FREQ: edges come too fast for an interrupt (1 MHz = every
// 8 cycles), so start the timer, wait an exact number of CPU cycles with
// interrupts off, and stop it between the last wanted edge and the next one.
static void burstSync() {
  resetBurstOutput();
  OCR1A  = burstTop;
  TCCR1A = _BV(COM1A0);              // toggle OC1A on compare match
  uint16_t loops = burstLoops;
  const uint8_t start = _BV(WGM12) | _BV(CS10);
  uint8_t sreg = SREG;
  cli();
  asm volatile(
    "sts %[ctl], %[start]      \n\t"   // timer starts            (2 cycles)
    "1: sbiw %A[n], 1          \n\t"   // loop: 4 cycles/iteration,
    "brne 1b                   \n\t"   //       3 on the last one
    "sts %[ctl], __zero_reg__  \n\t"   // timer stops: 4*loops+1 cycles after start
    : [n] "+w" (loops)
    : [ctl] "n" (_SFR_MEM_ADDR(TCCR1B)), [start] "r" (start)
    : "memory");
  SREG = sreg;
  TCCR1A = 0;                        // pin back to PORTB (high)
}

// OUT_4 comparator, rising edge
ISR(INT0_vect) {
  if (!detectedDepth) {
    depthDetectSample = sampleIndex;
    detectedDepth = 1;
  }
}

// =====================================================================
// Settings: get / set with validation, EEPROM
// =====================================================================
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

// Returns nullptr on success, or an error message in flash.
static PGM_P setParam(uint8_t id, uint32_t v) {
  switch (id) {
    case P_NUM_SAMPLES:
      if (v < MIN_SAMPLES || v > MAX_SAMPLES) return PSTR("ERR num_samples out of range");
      S.numSamples = v;
      if (S.blindzone >= v) S.blindzone = v - 1;
      return nullptr;
    case P_BLINDZONE:
      if (v >= S.numSamples) return PSTR("ERR blindzone must be < num_samples");
      S.blindzone = v;
      return nullptr;
    case P_DEPTH_MODE:
      if (v > DEPTH_MODE_SW) return PSTR("ERR unknown depth mode");
      S.depthMode = v;
      return nullptr;
    case P_SW_THRESHOLD:
      if (v > 255) return PSTR("ERR sw_threshold must be 0-255");
      S.swThreshold = v;
      return nullptr;
    case P_TUSS_THRESHOLD:
      if (v > 255) return PSTR("ERR tuss_threshold must be 0-255");
      S.tussThreshold = v;
      return nullptr;
    case P_BPF:
      if (v > 255) return PSTR("ERR bpf must be 0-255");
      S.bpfReg = v;
      return nullptr;
    case P_LNA_GAIN:
      if (v > 3) return PSTR("ERR lna_gain must be 0-3");
      S.lnaGain = v;
      return nullptr;
    case P_DRIVE_FREQ:
      if (v < MIN_DRIVE_FREQ || v > MAX_DRIVE_FREQ) return PSTR("ERR drive_freq out of range");
      S.driveFreq = v;
      applyDrive();
      return nullptr;
    case P_BURST_PULSES:
      if (v < 1 || v > MAX_BURST_PULSES) return PSTR("ERR burst_pulses out of range");
      S.burstPulses = v;
      applyDrive();
      return nullptr;
    case P_ADC_PRESCALER:
      if (v != 16 && v != 32 && v != 64 && v != 128) return PSTR("ERR adc_prescaler must be 16/32/64/128");
      S.adcPrescaler = v;
      return nullptr;
    case P_PING_INTERVAL:
      if (v > MAX_PING_INTERVAL_MS) return PSTR("ERR ping_interval out of range");
      S.pingIntervalMs = v;
      return nullptr;
    case P_STREAMING:
      if (v > 1) return PSTR("ERR streaming must be 0/1");
      S.streaming = v;
      return nullptr;
    case P_VDRV:
      if (v > 127) return PSTR("ERR vdrv must be 0-127 (bit 7 is reserved)");
      S.vdrvReg = v;
      return nullptr;
    case P_BPF2:
      if (v > 0x3F) return PSTR("ERR bpf2 must be 0-0x3F");
      S.bpf2Reg = v;
      return nullptr;
    case P_LOGAMP:
      if (v > 255) return PSTR("ERR logamp must be 0-255");
      S.logampReg = v;
      return nullptr;
    case P_DEV_CTRL2:
      if (v & ~0xC4UL) return PSTR("ERR dev_ctrl2: only bits 7, 6 and 2 (LNA gain is separate)");
      S.devCtrl2 = v;
      return nullptr;
    case P_VDRV_WAIT:
      if (v > 200) return PSTR("ERR vdrv_wait must be 0-200 ms");
      S.vdrvWaitMs = v;
      return nullptr;
  }
  return PSTR("ERR unknown parameter");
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
  memcpy_P(&S, &DEFAULTS, sizeof(Settings));
  applyDrive();
}

static bool loadSettings() {
  loadDefaults();
  Stored st;
  eeprom_read_block(&st, &eeStored, sizeof(st));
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
  eeprom_update_block(&st, &eeStored, sizeof(st));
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
      if (len != 5) { sendTextP(PSTR("ERR bad SET_PARAM length")); sendSettings(); break; }
      uint32_t v = (uint32_t)p[1] | ((uint32_t)p[2] << 8) | ((uint32_t)p[3] << 16) | ((uint32_t)p[4] << 24);
      PGM_P err = setParam(p[0], v);
      if (err) sendTextP(err);
      else if (isTussParam(p[0])) applyTuss();
      sendSettings();
      break;
    }

    case CMD_SAVE:
      saveSettings();
      sendTextP(PSTR("Settings saved to EEPROM"));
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
      if (len != 2) { sendTextP(PSTR("ERR bad TUSS_WRITE length")); break; }
      tussWrite(p[0], p[1]);
      sendReg(p[0]);
      break;

    case CMD_TUSS_READ:
      if (len != 1) { sendTextP(PSTR("ERR bad TUSS_READ length")); break; }
      sendReg(p[0]);
      break;

    default:
      sendTextP(PSTR("ERR unknown command"));
  }
}

static void processCommands() {
  static uint8_t state, type, pos, chk;
  static uint16_t len;
  static uint8_t payload[MAX_CMD_PAYLOAD];

  while (rxTail != rxHead) {
    uint8_t b = rxBuf[rxTail];
    rxTail = (rxTail + 1) & (RX_BUF_SIZE - 1);

    switch (state) {
      case 0: if (b == SYNC1) state = 1; break;
      case 1: state = (b == SYNC2) ? 2 : (b == SYNC1 ? 1 : 0); break;
      case 2: type = b; chk = b; state = 3; break;
      case 3: len = b; chk ^= b; state = 4; break;
      case 4:
        len |= (uint16_t)b << 8;
        chk ^= b;
        pos = 0;
        state = (len > MAX_CMD_PAYLOAD) ? 0 : (len ? 5 : 6);
        break;
      case 5:
        payload[pos++] = b;
        chk ^= b;
        if (pos >= len) state = 6;
        break;
      case 6:
        state = 0;
        if (b == chk) handleCommand(type, payload, len);
        else sendTextP(PSTR("ERR command checksum"));
        break;
    }
  }
}

// =====================================================================
// One ping: burst, stream samples, report depth
// =====================================================================
static uint8_t adcPrescalerBits(uint8_t div) {
  switch (div) {
    case 32:  return _BV(ADPS2) | _BV(ADPS0);
    case 64:  return _BV(ADPS2) | _BV(ADPS1);
    case 128: return _BV(ADPS2) | _BV(ADPS1) | _BV(ADPS0);
    default:  return _BV(ADPS2);                         // 16
  }
}

// TUSS4470 status before a burst: optionally waits for VDRV to be charged, and reports
// changes as text messages (rate-limited, the echo trailer carries the status of every ping).
static uint8_t checkStatus() {
  static uint8_t lastFlt, vdrvLow, hold;
  const bool regulated = !(S.vdrvReg & 0x20);       // VDRV_READY means nothing with an external supply
  uint8_t st = tussRead(0x1C) & 0x0F;
  uint8_t flags = ST_VALID;
  if (regulated && S.vdrvWaitMs && !(st & 0x08)) {
    // about 120 us per poll (100 us + SPI read)
    for (uint16_t polls = S.vdrvWaitMs * 8; polls && !(st & 0x08); polls--) {
      _delay_us(100);
      st = tussRead(0x1C) & 0x0F;
    }
    if (!(st & 0x08)) flags |= ST_WAIT_TIMEOUT;
  }
  if (hold) hold--;
  const uint8_t flt = st & 0x07;
  if (flt != lastFlt && !hold) {
    const uint8_t neu = flt & ~lastFlt;
    if (neu & 0x04) sendTextP(PSTR("WARN TUSS4470: the burst had fewer pulses than set (PULSE_NUM_FLT)"));
    if (neu & 0x02) sendTextP(PSTR("WARN TUSS4470: driver stuck during the burst (DRV_PULSE_FLT) - check IO2 and the drive frequency"));
    if (neu & 0x01) sendTextP(PSTR("ERR TUSS4470: internal memory CRC error (EE_CRC_FLT)"));
    if (!flt) sendTextP(PSTR("TUSS4470 faults cleared"));
    lastFlt = flt;
    hold = 100;
  }
  if (regulated && !(st & 0x08)) {
    if (!vdrvLow && !hold) {
      sendTextP(PSTR("WARN VDRV was not fully charged before the burst: transmit level varies. Longer pause, 20 mA charge current or 'wait for charge' help"));
      hold = 100;
    }
    vdrvLow = 200;                                  // stays "low" until 200 pings in a row were charged
  } else if (vdrvLow) {
    vdrvLow--;
  }
  return flags | st;
}

// =====================================================================
// Slow analog inputs (between pings): VDRV on A1, NTC on A2
// =====================================================================
// One 10-bit conversion, AVcc reference, 125 kHz ADC clock (~104 us). The first
// conversion after a channel change is thrown away so the sample-and-hold settles.
static uint16_t adcRead10(uint8_t ch) {
  ADMUX  = _BV(REFS0) | (ch & 0x07);                   // right-adjusted
  ADCSRA = _BV(ADEN) | _BV(ADIF) | _BV(ADPS2) | _BV(ADPS1) | _BV(ADPS0);
  uint16_t v = 0;
  for (uint8_t k = 0; k < 2; k++) {
    ADCSRA |= _BV(ADSC);
    while (ADCSRA & _BV(ADSC));
    v = ADC;
  }
  return v;
}

// The real AVcc in 10 mV: measure the internal 1.1 V bandgap against AVcc.
// The bandgap needs ~70 us to settle after it is selected: the first 4 conversions are dropped.
static uint16_t readVccX100() {
  ADMUX  = _BV(REFS0) | 0x0E;                          // AVcc reference, input = 1.1 V bandgap
  ADCSRA = _BV(ADEN) | _BV(ADIF) | _BV(ADPS2) | _BV(ADPS1) | _BV(ADPS0);
  uint16_t sum = 0;
  for (uint8_t k = 0; k < 8; k++) {
    ADCSRA |= _BV(ADSC);
    while (ADCSRA & _BV(ADSC));
    if (k >= 4) sum += ADC;
  }
  if (sum < 4) return 0;
  return (uint16_t)((1100UL * 1023UL * 4UL / 10UL + sum / 2) / sum);   // 1.1 V * 1023 / reading
}

// ADC reference (the Arduino's 5 V) in 10 mV: measured every few pings with VCC_AUTO,
// else the fixed ADC_VREF_X100. On USB the 5 V is often only 4.6-4.9 V, which made VDRV read high.
static uint16_t vrefX100 = ADC_VREF_X100;

// "<prefix>4.62<suffix>" -- for messages that carry a voltage
static void sendTextX100P(PGM_P prefix, uint16_t v, PGM_P suffix) {
  char d[6];
  uint8_t k = 0;
  uint16_t ip = v / 100;
  if (ip >= 10) d[k++] = '0' + (ip / 10) % 10;
  d[k++] = '0' + ip % 10;
  d[k++] = '.';
  d[k++] = '0' + (v / 10) % 10;
  d[k++] = '0' + v % 10;
  uint16_t n = strlen_P(prefix) + k + strlen_P(suffix);
  txBegin(PKT_TEXT, n);
  while (pgm_read_byte(prefix)) txByte(pgm_read_byte(prefix++));
  for (uint8_t i = 0; i < k; i++) txByte(d[i]);
  while (pgm_read_byte(suffix)) txByte(pgm_read_byte(suffix++));
  txEnd();
}

static void updateVref() {
#if VCC_AUTO
  static bool warned;
  const uint32_t v = (uint32_t)readVccX100() * VCC_TRIM_X1000 / 1000UL;
  if (v >= 400 && v <= 560) {
    vrefX100 = (uint16_t)v;
  } else if (!warned) {
    warned = true;
    vrefX100 = ADC_VREF_X100;
    sendTextP(PSTR("WARN could not measure the Arduino's 5 V supply: VDRV is calculated with ADC_VREF_X100 from settings.h"));
  }
#endif
}

static void reportVref() {
#if VCC_AUTO
  sendTextX100P(PSTR("Arduino 5 V supply measured: "), vrefX100, PSTR(" V (VDRV reading uses it)"));
#else
  sendTextX100P(PSTR("VDRV reading assumes a "), vrefX100, PSTR(" V supply (ADC_VREF_X100, VCC_AUTO is off)"));
#endif
}

static uint16_t readVdrvX100() {
#if VDRV_SENSE
  const uint32_t a = adcRead10(1);
  return (uint16_t)((a * vrefX100 * (VDRV_DIV_TOP_K + VDRV_DIV_BOTTOM_K) + 511UL * VDRV_DIV_BOTTOM_K)
                    / (1023UL * VDRV_DIV_BOTTOM_K));
#else
  return VDRV_NONE;
#endif
}

static int16_t readTempX100() {
#if NTC_SENSE
  const uint16_t a = adcRead10(2);
  if (a < 10 || a > 1013) return TEMP_NONE;           // open (no NTC) or shorted
  const float r = NTC_PULLUP_OHM * a / (1023.0f - a);
  const float t = 1.0f / (1.0f / 298.15f + logf(r / NTC_R25_OHM) / NTC_BETA) - 273.15f;
  if (t < -55.0f || t > 150.0f) return TEMP_NONE;
  return (int16_t)lroundf(t * 100.0f);
#else
  return TEMP_NONE;
#endif
}

static void ping() {
  const uint8_t status = checkStatus();

  // VDRV just before the burst (the charged level), temperature every few pings
  static int16_t  tempX100 = TEMP_NONE;
  static uint8_t  tempCountdown;
  if (!tempCountdown) { updateVref(); tempX100 = readTempX100(); tempCountdown = NTC_EVERY_PINGS; }
  const uint16_t vdrvX100 = readVdrvX100();
  tempCountdown--;
  ADMUX = _BV(REFS0) | _BV(ADLAR);     // back to ADC0, 8-bit (left-adjusted) for the echo

  const uint16_t n  = S.numSamples;
  const uint16_t bz = S.blindzone;
  const uint8_t  thr = S.swThreshold;
  uint8_t  maxV = 0;
  uint16_t maxI = DEPTH_NONE;
  uint16_t swI  = DEPTH_NONE;

  // free-running ADC at the selected rate (writing ADIF = 1 clears the flag)
  ADCSRA = _BV(ADEN) | _BV(ADSC) | _BV(ADATE) | _BV(ADIF) | adcPrescalerBits(S.adcPrescaler);

  txBegin(PKT_ECHO, n + ECHO_TRAILER_SIZE);
  uint8_t cs = txChk;

  detectedDepth = 1;                   // ignore OUT_4 edges until the blind zone ends
  depthDetectSample = DEPTH_NONE;

  uint16_t i = 0;
  tussWrite(0x1B, 0x01);               // start time-of-flight (also clears VDRV_TRIGGER, see datasheet 7.3.1)
  if (S.driveFreq > ISR_BURST_MAX_FREQ) {
    // Sampling pauses during the interrupts-off burst. Send a placeholder (0xFF,
    // "transmitting") for every sample period it took, so all later samples keep
    // their correct time and the depth stays right.
    burstSync();
    uint16_t fill = burstCycles / (13u * S.adcPrescaler);
    if (fill > n) fill = n;
    for (; i < fill; i++) { uartPut(0xFF); cs ^= 0xFF; }
    if (bz < i) detectedDepth = 0;     // blind zone already over
  } else {
    startTransducerBurst();
  }
  ADCSRA |= _BV(ADIF);                 // discard stale conversion

  for (; i < n; i++) {
    while (!(ADCSRA & _BV(ADIF)));     // hardware-timed sample period
    ADCSRA |= _BV(ADIF);
    uint8_t v = ADCH;
    uartPut(v);                        // 10 us per byte at 1 Mbaud < 13 us per sample
    cs ^= v;

    cli(); sampleIndex = i; sei();     // atomic for INT0
    if (i >= bz) {
      if (i == bz) detectedDepth = 0;  // arm OUT_4 detection
      if (v > maxV) { maxV = v; maxI = i; }
      if (swI == DEPTH_NONE && v >= thr) swI = i;
    }
  }

  tussWrite(0x1B, 0x02);               // stop time-of-flight, VDRV_TRIGGER: recharge during the pause
  stopTransducer();                    // safety, normally already stopped

  uint16_t depth;
  switch (S.depthMode) {
    case DEPTH_MODE_MAX: depth = maxI; break;
    case DEPTH_MODE_SW:  depth = swI;  break;
    default:
      cli(); depth = depthDetectSample; sei();
  }

  txChk = cs;
  tx16(depth);
  tx16((uint16_t)tempX100);
  tx16(vdrvX100);
  tx16(pingSeq++);
  txByte(S.adcPrescaler);
  txByte(status);
  txEnd();
}

// DEVICE_ID must read 0xB9: tells a missing or unpowered chip / broken SPI apart from a quiet transducer
static void checkChip() {
  const uint8_t id = tussRead(0x1D), rev = tussRead(0x1E);
  if (id == 0xB9) sendTextHexP(PSTR("TUSS4470 found, revision "), rev, PSTR(""));
  else sendTextHexP(PSTR("ERR TUSS4470 not found: DEVICE_ID reads "), id,
                    PSTR(" instead of 0xB9. Check the shield's power (VPWR, VDD) and the SPI wiring."));
}

// =====================================================================
// setup / loop
// =====================================================================
void setup() {
  TIMSK0 = 0;                          // no millis() interrupt: removes sampling jitter

  uartInit();
  spiInit();

  // Boost converter enable (D7). Started first so VPWR has settled before the chip
  // check and the first burst (the LM2733 has no soft-start: ~2 ms inrush).
  DDRD |= _BV(PD7);
#if BOOST_ENABLE
  PORTD |= _BV(PD7);
  _delay_ms(20);
#else
  PORTD &= ~_BV(PD7);
#endif

  DDRB  |= _BV(PB0) | _BV(PB1);        // IO1, IO2 outputs
  PORTB |= _BV(PB0);                   // IO1 high
  PORTB |= _BV(PB1);                   // IO2 idle high (see resetBurstOutput)

  DDRD  &= ~_BV(PD2);                  // OUT_4 input with pull-up
  PORTD |= _BV(PD2);
  EICRA  = _BV(ISC01) | _BV(ISC00);    // INT0 on rising edge
  EIFR   = _BV(INTF0);
  EIMSK  = _BV(INT0);

  // ADC0, AVcc reference, left-adjusted (8-bit result in ADCH)
  ADMUX  = _BV(REFS0) | _BV(ADLAR);
  ADCSRB = 0;
  DIDR0  = _BV(ADC0D) | _BV(ADC1D) | _BV(ADC2D);

  bool fromEeprom = loadSettings();
  applyTuss();

  sei();
  sendTextP(PSTR("Open Echo firmware " FW_VERSION));
  updateVref();
  ADMUX = _BV(REFS0) | _BV(ADLAR);     // back to ADC0, 8-bit, for the echo
  reportVref();
  if (!fromEeprom) sendTextP(PSTR("Using default settings (nothing saved in EEPROM for this firmware version)"));
  checkChip();
  sendSettings();
}

void loop() {
  processCommands();

  bool pinged = false;
  if (S.streaming || singleShot) {
    singleShot = 0;
    ping();
    pinged = true;
  }

  // Pause between pings, still answering commands. After a ping the full pause
  // is always kept, also when the next CMD_PING_ONCE is already waiting: the
  // VDRV capacitor then gets the same recharge time before every burst, so
  // host-timed pings (dual frequency) have a constant transmit level. Only an
  // idle sonar reacts to CMD_PING_ONCE straight away.
  for (uint16_t ms = S.pingIntervalMs; ms; ms--) {
    _delay_ms(1);
    processCommands();
    if (singleShot && !pinged) break;
  }
}
