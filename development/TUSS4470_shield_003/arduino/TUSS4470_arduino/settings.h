#pragma once
// =====================================================================
// Open Echo build settings and power-on defaults.
//
// Everything in the DEFAULTS section can be changed at runtime from the
// PC interface and stored in EEPROM ("Save to EEPROM"). Saved settings
// win over these defaults; "Factory defaults" in the interface restores them.
// =====================================================================

#define FW_VERSION "3.0"

// ---------------------- SERIAL (compile-time only) ----------------------
// Must be exact at 16 MHz and fast enough to stream one byte per 13 us:
// 1000000 or 2000000. Must match the baud rate selected in the interface.
#define UART_BAUD 1000000UL

// ---------------------- LIMITS ----------------------
#define MIN_SAMPLES          100
#define MAX_SAMPLES          20000    // 260 ms at 13 us/sample (~190 m in water)
#define MIN_DRIVE_FREQ       20000UL
#define MAX_DRIVE_FREQ       1000000UL
// Up to this frequency the burst pulses are counted by an interrupt while
// sampling continues. Above it, the burst is timed by cycle-counting with
// interrupts off (exact pulse count, sampling pauses for the burst only).
#define ISR_BURST_MAX_FREQ   100000UL
#define MAX_BURST_PULSES     63
#define MAX_PING_INTERVAL_MS 5000

// ---------------------- DEFAULTS ----------------------
// Samples per ping. Each sample takes 13 us * (ADC prescaler / 16).
#define DEFAULT_NUM_SAMPLES      1800

// Samples to ignore for bottom detection after the burst (transducer ringing).
#define DEFAULT_BLINDZONE        450

// 0 = TUSS4470 threshold comparator (OUT_4), 1 = strongest echo, 2 = software threshold
#define DEFAULT_DEPTH_MODE       1

// Software threshold (0-255) for depth mode 2.
#define DEFAULT_SW_THRESHOLD     128

// ECHO_INT_CONFIG (0x17): bit 4 = comparator enable, bits 3:0 = threshold level.
#define DEFAULT_TUSS_THRESHOLD   0x1F

// BPF_CONFIG_1 (0x10): band-pass centre frequency, see TUSS4470 datasheet table 7-1.
// 0x00 = 40.6 kHz, 0x09 = 66.7 kHz, 0x10 = 97.5 kHz, 0x18 = 151 kHz, 0x1E = 206 kHz.
// Bit 7 = use the trim in BPF_CONFIG_2 (extended range), bit 6 = high-pass instead of band-pass.
#define DEFAULT_BPF_REG          0x00

// BPF_CONFIG_2 (0x11): bits 5:4 filter Q (0 = 4, 1 = 5, 2 = 2, 3 = 3), bits 3:0 centre trim offset.
#define DEFAULT_BPF2_REG         0x00

// DEV_CTRL_1 (0x12): log-amp slope / intercept. 0x00 = factory calibration (bit 7 = override).
#define DEFAULT_LOGAMP_REG       0x00

// DEV_CTRL_2 (0x13) except the LNA gain bits: bit 2 = VOUT scaled to 5 V instead of 3.3 V,
// bits 7 / 6 = disable the first / last log-amp stage.
#define DEFAULT_DEV_CTRL2        0x00

// DEV_CTRL_2 (0x13) LNA gain: 0 = 15 V/V, 1 = 10 V/V, 2 = 20 V/V, 3 = 12.5 V/V
#define DEFAULT_LNA_GAIN         0x01

// VDRV_CTRL (0x16): bits 3:0 = drive voltage 5 + n V, bit 4 = 20 mA charge current (else 10 mA),
// bit 5 = VDRV Hi-Z (external supply), bit 6 = stop charging while listening.
#define DEFAULT_VDRV_REG         0x0F

// Before each burst, wait up to this many ms for VDRV to be fully charged (0 = don't wait).
#define DEFAULT_VDRV_WAIT_MS     0

// Transducer drive frequency (Hz) and number of pulses per burst.
#define DEFAULT_DRIVE_FREQ       40000UL
#define DEFAULT_BURST_PULSES     16

// ADC prescaler: 16 = 13 us, 32 = 26 us, 64 = 52 us, 128 = 104 us per sample.
#define DEFAULT_ADC_PRESCALER    16

// Pause between pings in ms.
#define DEFAULT_PING_INTERVAL_MS 10

// 1 = ping continuously after power-up, 0 = wait for commands.
#define DEFAULT_STREAMING        1
