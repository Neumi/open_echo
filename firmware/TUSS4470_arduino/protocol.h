#pragma once
// =====================================================================
// Open Echo serial protocol, version 3
// Mirrored in web_interface/echo_interface.html (PKT_*, CMD_*, PARAM_IDS) -- keep both in sync.
// =====================================================================
//
// Every packet, in both directions:
//
//   0xAA 0x55 | type u8 | length u16 LE | payload[length] | checksum u8
//
//   checksum = XOR of type, both length bytes and every payload byte.
//   All multi-byte values are little-endian.
//
// ---------------------------------------------------------------------
// Device -> PC
// ---------------------------------------------------------------------
//   PKT_ECHO      samples[N] u8, then trailer (9 bytes):
//                   depth_index u16   (DEPTH_NONE = no bottom found)
//                   temp_x100   i16   (TEMP_NONE  = not measured)
//                   vdrv_x100   u16   (VDRV_NONE  = not measured)
//                   sequence    u16   (increments every ping, for drop detection)
//                   adc_prescaler u8  (sample period = 13 * prescaler / 16 MHz)
//                   status u8         (v3: ST_VALID | ST_WAIT_TIMEOUT | DEV_STAT bits 3:0,
//                                      read just before this ping's burst)
//                 N = length - 10   (v2 had no status byte: N = length - 9. The status byte
//                                    always has bits 6 and 5 set, the v2 prescaler byte never
//                                    has both, so a reader can tell the two apart.)
//   PKT_SETTINGS  proto_version u8 + Settings struct (see .ino, 23 bytes)
//   PKT_TEXT      ASCII message (boot banner, chip check, errors, "WARN ..." on TUSS4470
//                 faults and uncharged VDRV, confirmations)
//   PKT_REG       addr u8, value u8 (TUSS4470 register read-back)
//
// ---------------------------------------------------------------------
// PC -> Device   (every command except CMD_PING_ONCE gets a reply)
// ---------------------------------------------------------------------
//   CMD_GET_SETTINGS  -                      -> PKT_SETTINGS
//   CMD_SET_PARAM     param_id u8, value u32 -> [PKT_TEXT error] + PKT_SETTINGS
//   CMD_SAVE          -                      -> PKT_TEXT   (store to EEPROM)
//   CMD_DEFAULTS      -                      -> PKT_SETTINGS (not saved until CMD_SAVE)
//   CMD_PING_ONCE     -                      -> one PKT_ECHO (useful when streaming is off)
//   CMD_TUSS_WRITE    addr u8, value u8      -> PKT_REG (read-back)
//   CMD_TUSS_READ     addr u8                -> PKT_REG
//
// Commands are only executed between pings, never during sampling.

#define PROTO_VERSION 3

#define SYNC1 0xAA
#define SYNC2 0x55

// device -> PC
#define PKT_ECHO     0x01
#define PKT_SETTINGS 0x02
#define PKT_TEXT     0x03
#define PKT_REG      0x04

// PC -> device
#define CMD_GET_SETTINGS 0x10
#define CMD_SET_PARAM    0x11
#define CMD_SAVE         0x12
#define CMD_DEFAULTS     0x13
#define CMD_PING_ONCE    0x14
#define CMD_TUSS_WRITE   0x15
#define CMD_TUSS_READ    0x16

// CMD_SET_PARAM ids
#define P_NUM_SAMPLES    0   // 100 .. MAX_SAMPLES
#define P_BLINDZONE      1   // 0 .. num_samples-1
#define P_DEPTH_MODE     2   // DEPTH_MODE_*
#define P_SW_THRESHOLD   3   // 0 .. 255
#define P_TUSS_THRESHOLD 4   // raw ECHO_INT_CONFIG (0x17)
#define P_BPF            5   // raw BPF_CONFIG_1 (0x10)
#define P_LNA_GAIN       6   // 0 .. 3 (DEV_CTRL_2, 0x13)
#define P_DRIVE_FREQ     7   // Hz, MIN_DRIVE_FREQ .. MAX_DRIVE_FREQ
#define P_BURST_PULSES   8   // 1 .. MAX_BURST_PULSES
#define P_ADC_PRESCALER  9   // 16, 32, 64, 128
#define P_PING_INTERVAL  10  // ms between pings, 0 .. MAX_PING_INTERVAL_MS
#define P_STREAMING      11  // 0 = stopped, 1 = continuous pings
#define P_VDRV           12  // raw VDRV_CTRL (0x16)
#define P_BPF2           13  // raw BPF_CONFIG_2 (0x11): bits 5:4 filter Q, bits 3:0 centre trim (0 .. 0x3F)
#define P_LOGAMP         14  // raw DEV_CTRL_1 (0x12): bit 7 override, 6:4 slope, 3:0 intercept
#define P_DEV_CTRL2      15  // DEV_CTRL_2 (0x13) bits 7, 6, 2 (log-amp stage disable, VOUT 5 V scale);
                             // bits 1:0 always come from P_LNA_GAIN
#define P_VDRV_WAIT      16  // max ms to wait for VDRV_READY before a burst, 0 = don't wait (0 .. 200)
#define P_COUNT          17

#define DEPTH_MODE_TUSS   0  // first OUT_4 comparator edge after the blind zone
#define DEPTH_MODE_MAX    1  // strongest sample after the blind zone
#define DEPTH_MODE_SW     2  // first sample >= sw_threshold after the blind zone

// echo trailer status byte
#define ST_VALID          0x60   // always set (tells v3 apart from v2, see above)
#define ST_WAIT_TIMEOUT   0x80   // VDRV was still not charged when the wait ran out
// bits 3:0 = DEV_STAT (0x1C): 3 VDRV_READY, 2 PULSE_NUM_FLT, 1 DRV_PULSE_FLT, 0 EE_CRC_FLT

#define ECHO_TRAILER_SIZE 10
#define SETTINGS_SIZE     23
#define MAX_CMD_PAYLOAD   8

#define DEPTH_NONE 0xFFFF
#define TEMP_NONE  ((int16_t)0x8000)
#define VDRV_NONE  0xFFFF
