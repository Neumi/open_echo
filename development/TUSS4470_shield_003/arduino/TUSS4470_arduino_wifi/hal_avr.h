#pragma once
// =====================================================================
// Uno R3 (ATmega328P, 16 MHz) -- same code as ../TUSS4470_arduino
// =====================================================================
// - Samples are streamed over the UART while they are converted: no sample
//   buffer, so the sample count is not limited by the 2 KB of RAM.
// - Sampling is hardware-timed (free-running ADC, 13 us * prescaler/16).
//   Commands are received by a small interrupt-driven buffer and executed
//   only between pings, so they never disturb the sample timing.
//
// Pins:  D10 = PB2 = TUSS CS     D11 = MOSI   D12 = MISO   D13 = SCK
//        D8  = PB0 = IO1         D9  = PB1 = IO2 (Timer1 OC1A burst output)
//        D2  = PD2 = OUT_4 threshold comparator (INT0)
//        A0  = ADC0 echo envelope, A1 = VDRV monitor, A2 = NTC
//        D7  = PD7 = boost converter enable (shield v3.2)

#include <avr/io.h>
#include <avr/interrupt.h>
#include <avr/eeprom.h>
#include <util/delay.h>

#define UBRR_VALUE ((F_CPU / 8UL / UART_BAUD) - 1)
static_assert(F_CPU == 16000000UL, "Timing assumes a 16 MHz Uno");
static_assert(F_CPU / 8UL / (UBRR_VALUE + 1) == UART_BAUD, "UART_BAUD is not exact at 16 MHz");
static_assert(UART_BAUD >= 800000UL, "UART_BAUD too slow to stream one byte per 13 us sample");
static_assert(MAX_DRIVE_FREQ <= F_CPU / 16, "Timer1 needs at least 8 cycles per half-wave");
static_assert(F_CPU / 2 / MIN_DRIVE_FREQ <= 65535UL, "MIN_DRIVE_FREQ too low for Timer1");

#define CS_LOW()  (PORTB &= ~_BV(PB2))
#define CS_HIGH() (PORTB |= _BV(PB2))

static uint16_t burstTop;     // Timer1 compare value for the drive frequency
static uint16_t burstLoops;   // interrupts-off burst: delay loop iterations
static uint16_t burstCycles;  // interrupts-off burst: CPU cycles from timer start to stop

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
static CmdParser serialCmd;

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

static inline void halPacketBegin() {}
static inline void halOut(uint8_t b) { uartPut(b); }
static inline void halPacketEnd() {}

static void halPoll() {
  while (rxTail != rxHead) {
    uint8_t b = rxBuf[rxTail];
    rxTail = (rxTail + 1) & (RX_BUF_SIZE - 1);
    parseCmdByte(serialCmd, b);
  }
}

static void halPause(uint16_t ms, bool pinged) {
  for (; ms; ms--) {
    _delay_ms(1);
    halPoll();
    if (singleShot && !pinged) break;
  }
}

static inline void halDelayUs(uint16_t us) { while (us--) _delay_us(1); }

static void halLoadStored(Stored &st)       { eeprom_read_block(&st, &eeStored, sizeof(st)); }
static void halSaveStored(const Stored &st) { eeprom_update_block(&st, &eeStored, sizeof(st)); }

static inline void halStartNetwork() {}

// =====================================================================
// SPI
// =====================================================================
static void spiInit() {
  PORTB |= _BV(PB2);                                       // CS idle high
  DDRB  |= _BV(PB2) | _BV(PB3) | _BV(PB5);                 // CS, MOSI, SCK out
  SPCR   = _BV(SPE) | _BV(MSTR) | _BV(CPHA) | _BV(SPR0);   // CPOL=0, CPHA=1, f/16
}

static uint8_t halSpiXfer(uint8_t b) {
  SPDR = b;
  while (!(SPSR & _BV(SPIF)));
  return SPDR;
}

static inline void halCsLow()  { CS_LOW(); }
static inline void halCsHigh() { CS_HIGH(); }

// Recompute burst timing. Called whenever drive frequency or pulse count change.
static void halApplyDrive() {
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
// ADC
// =====================================================================
static uint8_t adcPrescalerBits(uint8_t div) {
  switch (div) {
    case 32:  return _BV(ADPS2) | _BV(ADPS0);
    case 64:  return _BV(ADPS2) | _BV(ADPS1);
    case 128: return _BV(ADPS2) | _BV(ADPS1) | _BV(ADPS0);
    default:  return _BV(ADPS2);                         // 16
  }
}

// One 10-bit conversion, AVcc reference, 125 kHz ADC clock (~104 us). The first
// conversion after a channel change is thrown away so the sample-and-hold settles.
static uint16_t halAdc10(uint8_t ch) {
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
static uint16_t halVccX100() {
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

// =====================================================================
// One ping: burst, stream samples, report depth
// =====================================================================
static void doPing() {
  const uint8_t status = checkStatus();
  uint16_t vdrvX100;
  int16_t  tempX100;
  readSlowInputs(vdrvX100, tempX100);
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
  sendEchoTrailer(depth, tempX100, vdrvX100, status);
}

// =====================================================================
// setup
// =====================================================================
static void halInit() {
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

  sei();
}
