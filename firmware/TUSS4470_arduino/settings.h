#pragma once
// =====================================================================
// Open Echo build settings and power-on defaults (Uno R3, UNO R4 WiFi, UNO R4 Minima).
//
// Everything in the DEFAULTS section can be changed at runtime from the
// PC interface and stored in EEPROM ("Save to EEPROM"). Saved settings
// win over these defaults; "Factory defaults" in the interface restores them.
// =====================================================================

#define FW_VERSION "3.2"

// ---------------------- HARDWARE (compile-time only) ----------------------
// Shield v3.2: D7 drives the LM2733 boost converter's SHDN pin (100k pull-down on the
// board, so the boost is off until the firmware turns it on). 1 = boost on at power-up,
// 0 = keep it off (e.g. when VPWR comes from an external supply via J8 pin 1).
// Harmless on older shields, where D7 is not connected.
#define BOOST_ENABLE         1

// VDRV monitor on A1: divider VDRV -> R8 (top) -> A1 -> R9 (bottom) -> GND, in kOhm.
// Shield v3.2: 750k / 62k (measures VDRV). Shield v3: 75k / 10k (measures vINN after D5).
// Set VDRV_SENSE to 0 to send "not measured" instead. Shield v2: set 0 (nothing on A1).
#define VDRV_SENSE           1
#define VDRV_DIV_TOP_K       750UL
#define VDRV_DIV_BOTTOM_K    62UL
// ADC reference = AVcc, in 10 mV (500 = 5.00 V). Only used with VCC_AUTO 0, or as the
// fallback when the 5 V can't be measured.
#define ADC_VREF_X100        500UL
// The ADC measures A1 against the Arduino's own 5 V, which differs from board to board
// (UNO R4 on USB ~4.7-4.8 V behind its input diode, Uno R3 often 5.0-5.2 V): with a fixed
// 5.00 V, VDRV then reads a few % off.
// VCC_AUTO 1 = measure the real 5 V every few pings and use it (ADC_VREF_X100 is then only
// the fallback). Uno R3: ATmega328P internal 1.1 V bandgap. UNO R4: the RA4M1's 1.43 V
// internal reference and the board's own 5 V divider (as the R4 core's analogReference()).
// These internal references vary a few % from chip to chip. For an exact value measure the
// 5 V pin with a meter and set VCC_TRIM_X1000 = 1000 * meter / reported, e.g. the meter says
// 4.70 V and the startup message says 4.62 V: 1000 * 470 / 462 = 1017.
#define VCC_AUTO             1
#define VCC_TRIM_X1000       1000UL

// NTC on A2 (shield v3.2 connector J4): 10k pull-up to VDD, NTC to GND. Ratiometric,
// valid as long as the shield's VDD (IOREF) equals the ADC reference (Uno: both 5 V).
// Set NTC_SENSE to 0 to send "not measured" instead (shield v2 and v3: set 0, A2 is not
// connected there, so the reading would be random). Without an NTC the reading is
// reported as "not measured" automatically.
#define NTC_SENSE            1
#define NTC_PULLUP_OHM       10000.0f
#define NTC_R25_OHM          10000.0f   // NTC resistance at 25 °C
#define NTC_BETA             3950.0f    // NTC beta value (B25/85), see its datasheet
#define NTC_EVERY_PINGS      16         // temperature changes slowly: measure every N pings

// ---------------------- SERIAL (compile-time only) ----------------------
// Uno R3: must be exact at 16 MHz and fast enough to stream one byte per 13 us:
// 1000000 or 2000000. UNO R4: the same value is used for Serial (the R4 sends each ping
// after it is sampled, so a slower rate only lowers the ping rate). Must match the baud
// rate selected in the interface.
#define UART_BAUD 1000000UL

// ---------------------- WIFI (UNO R4 WiFi only, compile-time) ----------------------
// The UNO R4 WiFi opens its own WiFi network (access point). Connect the computer to it,
// open echo_interface.html and enter WIFI_AP_IP as the bridge address (Settings -> Bridge).
// Serial over USB keeps working at the same time. Other boards ignore this section.
#define WIFI_ENABLE          1
#define WIFI_AP_SSID         "OpenEcho"      // 4 hex digits from the board's MAC are added: "OpenEcho-1A2B"
#define WIFI_AP_PASSWORD     "openecho"      // 8 to 63 characters (WPA2), or "" for an open network
#define WIFI_AP_CHANNEL      6
#define WIFI_AP_IP           192, 168, 4, 1
// The R4's WiFi chip (ESP32-S3) is connected through a 115200 baud UART: about 10 KB/s.
// A 1800-sample ping is ~1.8 KB, so the sonar pings about 4-5 times per second while
// the interface is connected over WiFi. Fewer samples per ping = more pings per second.
#define WIFI_WRITE_CHUNK     1024            // bytes per write to the WiFi chip

// ---------------------- LIMITS ----------------------
#define MIN_SAMPLES          100
#if defined(ARDUINO_UNOR4_WIFI) || defined(ARDUINO_UNOR4_MINIMA)
#define MAX_SAMPLES          12000    // UNO R4: one ping is buffered in RAM (32 KB). 156 ms (~115 m in water)
#else
#define MAX_SAMPLES          20000    // Uno R3: streamed, no buffer. 260 ms at 13 us/sample (~190 m in water)
#endif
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
