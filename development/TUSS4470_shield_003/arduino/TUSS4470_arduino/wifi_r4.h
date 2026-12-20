#pragma once
// =====================================================================
// UNO R4 WiFi: access point + the part of open_echo_bridge.py the interface uses
// =====================================================================
// The board opens its own WiFi network (WIFI_AP_SSID-xxxx, settings.h). On a computer
// connected to it, echo_interface.html (opened as a file, or from any http:// address)
// connects with Settings -> Bridge -> 192.168.4.1, and the sonar appears in the port list.
//
//   GET /api/info        {"app":"open_echo_bridge", ...}   (what the interface checks)
//   GET /api/devices     one device: the sonar
//   GET /api/recordings  []  (no recording on the board)
//   GET /ws?dev=sonar    WebSocket: binary frames = raw protocol bytes both ways,
//                        text frames = JSON state messages, as the Python bridge
//   GET /                short help page
//
// One WebSocket client at a time: a new connection replaces the old one.
// The ESP32-S3 WiFi chip is reached through a 115200 baud UART, so every WiFi call
// takes a few ms; they are spaced out (WIFI_POLL_MS, WIFI_ACCEPT_MS) and only made
// between pings, never while sampling.

#include <WiFiS3.h>
#include <strings.h>      // strncasecmp

#define WIFI_POLL_MS      20      // read the WebSocket this often
#define WIFI_ACCEPT_MS    100     // look for new HTTP connections this often
#define WIFI_ALIVE_MS     1000    // check that the WebSocket client is still there
#define HTTP_TIMEOUT_MS   3000

static WiFiServer httpServer(80);
static WiFiClient wsClient;
static bool       wsOpen, wifiUp;
static CmdParser  wifiCmd;
static char       apSsid[33];
static char       apIpStr[16];
static uint32_t   wsLastPoll, wsLastCheck, acceptLast;

struct HttpSlot {
  WiFiClient c;
  bool     used, firstLine, upgrade;
  uint32_t since;
  uint8_t  lineLen;
  char     line[100];
  char     method[8];
  char     path[64];
  char     key[32];
};
static HttpSlot httpSlots[2];
static char httpOut[960];

// =====================================================================
// SHA-1 + Base64 for the WebSocket handshake (RFC 6455)
// =====================================================================
static inline uint32_t rol32(uint32_t x, uint8_t n) { return (x << n) | (x >> (32 - n)); }

static void sha1(const uint8_t *msg, size_t len, uint8_t out[20]) {
  uint32_t h[5] = { 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0 };
  const uint64_t bits = (uint64_t)len * 8;
  const size_t total = ((len + 8) / 64 + 1) * 64;
  uint32_t w[80];
  for (size_t off = 0; off < total; off += 64) {
    for (uint8_t j = 0; j < 64; j++) {
      const size_t k = off + j;
      uint8_t b;
      if (k < len) b = msg[k];
      else if (k == len) b = 0x80;
      else if (k >= total - 8) b = (uint8_t)(bits >> (8 * (total - 1 - k)));
      else b = 0;
      if (!(j & 3)) w[j >> 2] = 0;
      w[j >> 2] |= (uint32_t)b << (24 - 8 * (j & 3));
    }
    for (uint8_t t = 16; t < 80; t++) w[t] = rol32(w[t - 3] ^ w[t - 8] ^ w[t - 14] ^ w[t - 16], 1);
    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
    for (uint8_t t = 0; t < 80; t++) {
      uint32_t f, k;
      if (t < 20)      { f = (b & c) | (~b & d);          k = 0x5A827999; }
      else if (t < 40) { f = b ^ c ^ d;                   k = 0x6ED9EBA1; }
      else if (t < 60) { f = (b & c) | (b & d) | (c & d); k = 0x8F1BBCDC; }
      else             { f = b ^ c ^ d;                   k = 0xCA62C1D6; }
      const uint32_t tmp = rol32(a, 5) + f + e + k + w[t];
      e = d; d = c; c = rol32(b, 30); b = a; a = tmp;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e;
  }
  for (uint8_t i = 0; i < 20; i++) out[i] = (uint8_t)(h[i >> 2] >> (24 - 8 * (i & 3)));
}

static void base64(const uint8_t *in, size_t n, char *out) {
  static const char tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  size_t o = 0;
  for (size_t i = 0; i < n; i += 3) {
    const uint32_t v = ((uint32_t)in[i] << 16) | (i + 1 < n ? (uint32_t)in[i + 1] << 8 : 0) | (i + 2 < n ? in[i + 2] : 0);
    out[o++] = tbl[(v >> 18) & 63];
    out[o++] = tbl[(v >> 12) & 63];
    out[o++] = i + 1 < n ? tbl[(v >> 6) & 63] : '=';
    out[o++] = i + 2 < n ? tbl[v & 63] : '=';
  }
  out[o] = 0;
}

static void wsAcceptKey(const char *key, char out[29]) {
  char buf[72];
  const int n = snprintf(buf, sizeof(buf), "%s258EAFA5-E914-47DA-95CA-C5AB0DC85B11", key);
  uint8_t digest[20];
  sha1((const uint8_t *)buf, (size_t)n, digest);
  base64(digest, 20, out);
}

// =====================================================================
// Writing
// =====================================================================
static bool wifiWriteAll(WiFiClient &c, const uint8_t *p, size_t n) {
  while (n) {
    const size_t k = n > WIFI_WRITE_CHUNK ? WIFI_WRITE_CHUNK : n;
    if (c.write(p, k) != k) return false;
    p += k;
    n -= k;
  }
  return true;
}

// One unmasked frame (server -> client). Writes the 2- or 4-byte header into the
// PKT_HEADROOM bytes in front of payload, so header and payload go out in one write.
static bool wsFrameTo(WiFiClient &c, uint8_t opcode, uint8_t *payload, uint16_t len) {
  uint8_t *h;
  if (len < 126) {
    h = payload - 2;
    h[1] = (uint8_t)len;
  } else {
    h = payload - 4;
    h[1] = 126;
    h[2] = (uint8_t)(len >> 8);
    h[3] = (uint8_t)len;
  }
  h[0] = 0x80 | opcode;                              // FIN + opcode
  return wifiWriteAll(c, h, (size_t)(payload + len - h));
}

static bool wsTextTo(WiFiClient &c, const char *s) {
  uint8_t b[PKT_HEADROOM + 200];
  size_t n = strlen(s);
  if (n > sizeof(b) - PKT_HEADROOM) n = sizeof(b) - PKT_HEADROOM;
  memcpy(b + PKT_HEADROOM, s, n);
  return wsFrameTo(c, 0x1, b + PKT_HEADROOM, (uint16_t)n);
}

// =====================================================================
// WebSocket client (the interface)
// =====================================================================
static struct {
  uint8_t  st, op, need, mask[4];
  uint16_t len, pos;
  uint8_t  ctl[125];
} wr;

static void wsDrop() {
  if (wsOpen) wsClient.stop();
  wsOpen = false;
  memset(&wr, 0, sizeof(wr));
  memset(&wifiCmd, 0, sizeof(wifiCmd));
}

static void wsSend(uint8_t opcode, uint8_t *payload, uint16_t len) {
  if (wsOpen && !wsFrameTo(wsClient, opcode, payload, len)) wsDrop();
}

static void wifiSendPacket(uint8_t *p, uint16_t n) { wsSend(0x2, p, n); }

static void wsFrameDone() {
  wr.st = 0;
  if (wr.op == 0x8) {                                // close: answer and hang up
    uint8_t b[PKT_HEADROOM];
    wsSend(0x8, b + PKT_HEADROOM, 0);
    wsDrop();
  } else if (wr.op == 0x9) {                         // ping -> pong with the same payload
    uint8_t b[PKT_HEADROOM + sizeof(wr.ctl)];
    const uint16_t n = wr.len < sizeof(wr.ctl) ? wr.len : sizeof(wr.ctl);
    memcpy(b + PKT_HEADROOM, wr.ctl, n);
    wsSend(0xA, b + PKT_HEADROOM, n);
  }
}

static void wsRxByte(uint8_t b) {
  switch (wr.st) {
    case 0:                                          // FIN, opcode
      wr.op = b & 0x0F;
      wr.st = 1;
      break;
    case 1:                                          // MASK, length
      if (!(b & 0x80) || (b & 0x7F) == 127) { wsDrop(); return; }   // clients must mask; no huge frames
      if ((b & 0x7F) == 126) { wr.len = 0; wr.need = 2; wr.st = 2; }
      else { wr.len = b & 0x7F; wr.need = 4; wr.st = 3; }
      break;
    case 2:                                          // 16-bit length
      wr.len = (uint16_t)((wr.len << 8) | b);
      if (--wr.need == 0) { wr.need = 4; wr.st = 3; }
      break;
    case 3:                                          // masking key
      wr.mask[4 - wr.need] = b;
      if (--wr.need == 0) {
        wr.pos = 0;
        if (wr.len) wr.st = 4; else wsFrameDone();
      }
      break;
    case 4: {                                        // payload
      const uint8_t v = b ^ wr.mask[wr.pos & 3];
      if (wr.op == 0x2) parseCmdByte(wifiCmd, v);    // binary: protocol bytes
      else if (wr.op >= 0x8 && wr.pos < sizeof(wr.ctl)) wr.ctl[wr.pos] = v;
      if (++wr.pos >= wr.len) wsFrameDone();
      break;
    }
  }
}

static void wsPoll() {
  if (!wsOpen) return;
  const int n = wsClient.available();
  if (n <= 0) return;
  uint8_t buf[64];
  const int k = wsClient.read(buf, n < (int)sizeof(buf) ? (size_t)n : sizeof(buf));
  for (int i = 0; i < k && wsOpen; i++) wsRxByte(buf[i]);
}

// =====================================================================
// HTTP
// =====================================================================
static void httpDone(HttpSlot &s) {
  s.c.stop();
  s.used = false;
}

static void httpReply(HttpSlot &s, const char *status, const char *type, const char *body) {
  const int n = snprintf(httpOut, sizeof(httpOut),
    "HTTP/1.1 %s\r\n"
    "Content-Type: %s\r\n"
    "Content-Length: %u\r\n"
    "Access-Control-Allow-Origin: *\r\n"
    "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
    "Access-Control-Allow-Headers: *\r\n"
    "Access-Control-Allow-Private-Network: true\r\n"
    "Cache-Control: no-store\r\n"
    "Connection: close\r\n\r\n%s",
    status, type, (unsigned)strlen(body), body);
  if (n > 0) wifiWriteAll(s.c, (const uint8_t *)httpOut, (size_t)n < sizeof(httpOut) ? (size_t)n : sizeof(httpOut) - 1);
  httpDone(s);
}

static void wsUpgrade(HttpSlot &s, const char *query) {
  if (!s.key[0]) { httpReply(s, "400 Bad Request", "text/plain", "Sec-WebSocket-Key missing"); return; }
  const bool nmea = strstr(query, "dev=nmea") != nullptr;
  char accept[29];
  wsAcceptKey(s.key, accept);
  const int n = snprintf(httpOut, sizeof(httpOut),
    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
    "Sec-WebSocket-Accept: %s\r\n\r\n", accept);

  if (nmea) {                                        // the interface's "NMEA via bridge" output
    wifiWriteAll(s.c, (const uint8_t *)httpOut, (size_t)n);
    wsTextTo(s.c, "{\"type\":\"state\",\"open\":false,\"fatal\":true,"
                  "\"desc\":\"NMEA output is not available on the board: use a serial NMEA port\"}");
    httpDone(s);
    return;
  }

  if (wsOpen) {                                      // one client at a time: the new one wins
    wsTextTo(wsClient, "{\"type\":\"state\",\"open\":false,\"fatal\":true,\"desc\":\"another computer connected\"}");
    wsDrop();
  }
  if (!wifiWriteAll(s.c, (const uint8_t *)httpOut, (size_t)n)) { httpDone(s); return; }
  wsClient = s.c;
  s.used = false;                                    // the slot's connection is now the WebSocket
  memset(&wr, 0, sizeof(wr));
  memset(&wifiCmd, 0, sizeof(wifiCmd));
  wsOpen = true;
  wsLastCheck = millis();

  char msg[120];
  snprintf(msg, sizeof(msg), "{\"type\":\"state\",\"open\":true,\"desc\":\"WiFi %s, %s\"}", apSsid, BOARD_NAME);
  wsTextTo(wsClient, msg);
  sendBanner();                                      // goes to the new client (and Serial)
  checkChip();
  reportVref();
}

static void httpRespond(HttpSlot &s) {
  char *query = strchr(s.path, '?');
  if (query) *query++ = 0;
  else query = s.path + strlen(s.path);
  const char *p = s.path;
  static char body[512];

  if (!strcmp(s.method, "OPTIONS")) {                // CORS / private network preflight
    httpReply(s, "204 No Content", "text/plain", "");
  } else if (!strcmp(p, "/ws")) {
    if (s.upgrade) wsUpgrade(s, query);
    else httpReply(s, "400 Bad Request", "text/plain", "WebSocket only");
  } else if (!strcmp(p, "/api/info")) {
    snprintf(body, sizeof(body),
      "{\"app\":\"open_echo_bridge\",\"version\":\"Open Echo firmware %s on %s\",\"host\":\"%s\","
      "\"board\":true,\"nmea\":null,\"recording\":null}", FW_VERSION, BOARD_NAME, apIpStr);
    httpReply(s, "200 OK", "application/json", body);
  } else if (!strcmp(p, "/api/devices")) {
    snprintf(body, sizeof(body),
      "[{\"id\":\"sonar\",\"label\":\"Open Echo %s\",\"kind\":\"wifi\",\"role\":\"sonar\",\"hint\":\"sonar\","
      "\"pinned\":true,\"open\":true,\"desc\":\"WiFi %s\",\"users\":%d}]", BOARD_NAME, apSsid, wsOpen ? 1 : 0);
    httpReply(s, "200 OK", "application/json", body);
  } else if (!strcmp(p, "/api/recordings")) {
    httpReply(s, "200 OK", "application/json", "[]");
  } else if (!strcmp(p, "/")) {
    snprintf(body, sizeof(body),
      "<!DOCTYPE html><meta charset=utf-8><title>Open Echo</title><body style=\"font-family:sans-serif\">"
      "<h1>Open Echo sonar (%s)</h1><p>Firmware %s. On this computer, open "
      "<b>development/TUSS4470_shield_003/web_interface/echo_interface.html</b> (as a file, in Chrome or Edge), "
      "go to the <b>Settings</b> tab and enter <b>%s</b> as the address in the <b>Bridge</b> box.</p></body>",
      BOARD_NAME, FW_VERSION, apIpStr);
    httpReply(s, "200 OK", "text/html; charset=utf-8", body);
  } else {
    httpReply(s, "404 Not Found", "text/plain", "not found");
  }
}

static void httpLine(HttpSlot &s) {
  if (s.firstLine) {
    s.firstLine = false;
    if (sscanf(s.line, "%7s %63s", s.method, s.path) != 2) { s.method[0] = 0; s.path[0] = 0; }
  } else if (!strncasecmp(s.line, "sec-websocket-key:", 18)) {
    const char *v = s.line + 18;
    while (*v == ' ') v++;
    strncpy(s.key, v, sizeof(s.key) - 1);
    s.key[sizeof(s.key) - 1] = 0;
  } else if (!strncasecmp(s.line, "upgrade:", 8) && (strstr(s.line, "ebsocket") || strstr(s.line, "EBSOCKET"))) {
    s.upgrade = true;
  }
}

static void httpService(HttpSlot &s) {
  const int n = s.c.available();
  if (n <= 0) {
    if (millis() - s.since > HTTP_TIMEOUT_MS) httpDone(s);
    return;
  }
  uint8_t buf[64];
  const int k = s.c.read(buf, n < (int)sizeof(buf) ? (size_t)n : sizeof(buf));
  for (int i = 0; i < k; i++) {
    const char ch = (char)buf[i];
    if (ch == '\r') continue;
    if (ch != '\n') {
      if (s.lineLen < sizeof(s.line) - 1) s.line[s.lineLen++] = ch;
      continue;
    }
    s.line[s.lineLen] = 0;
    if (!s.lineLen) { httpRespond(s); return; }      // empty line: end of the headers
    httpLine(s);
    s.lineLen = 0;
  }
}

static void httpAccept() {
  WiFiClient c = httpServer.accept();
  if (!c) return;
  HttpSlot *slot = nullptr;
  for (HttpSlot &h : httpSlots) if (!h.used) { slot = &h; break; }
  if (!slot) {                                       // all busy: drop the oldest
    slot = &httpSlots[0];
    for (HttpSlot &h : httpSlots) if (h.since < slot->since) slot = &h;
    httpDone(*slot);
  }
  slot->c = c;
  slot->used = true;
  slot->firstLine = true;
  slot->upgrade = false;
  slot->since = millis();
  slot->lineLen = 0;
  slot->method[0] = slot->path[0] = slot->key[0] = 0;
}

// =====================================================================
// Start / poll
// =====================================================================
static void wifiBegin() {
  if (WiFi.status() == WL_NO_SHIELD) {
    sendTextP(OE_FSTR("ERR WiFi module not responding: WiFi is off (Serial still works)"));
    return;
  }
  uint8_t mac[6] = { 0 };
  WiFi.macAddress(mac);
  uint16_t tag = 0;
  for (uint8_t i = 0; i < 6; i++) tag = (uint16_t)(tag * 31 + mac[i]);
  snprintf(apSsid, sizeof(apSsid), "%s-%04X", WIFI_AP_SSID, tag);

  WiFi.config(IPAddress(WIFI_AP_IP));
  const int st = strlen(WIFI_AP_PASSWORD) ? WiFi.beginAP(apSsid, WIFI_AP_PASSWORD, WIFI_AP_CHANNEL)
                                          : WiFi.beginAP(apSsid, WIFI_AP_CHANNEL);
  if (st != WL_AP_LISTENING) {
    sendTextP(OE_FSTR("ERR WiFi access point could not be started (WiFi firmware up to date? Password 8-63 characters?)"));
    return;
  }
  httpServer.begin();
  const IPAddress ip = WiFi.localIP();
  snprintf(apIpStr, sizeof(apIpStr), "%u.%u.%u.%u", ip[0], ip[1], ip[2], ip[3]);
  wifiUp = true;

  char msg[140];
  snprintf(msg, sizeof(msg), "WiFi access point %s is on. web_interface/echo_interface.html: Settings tab, Bridge address %s", apSsid, apIpStr);
  sendTextP(msg);
}

static void wifiPoll() {
  if (!wifiUp) return;
  const uint32_t now = millis();
  if (now - wsLastPoll >= WIFI_POLL_MS) { wsLastPoll = now; wsPoll(); }
  if (now - acceptLast >= WIFI_ACCEPT_MS) { acceptLast = now; httpAccept(); }
  for (HttpSlot &h : httpSlots) if (h.used) httpService(h);
  if (wsOpen && now - wsLastCheck >= WIFI_ALIVE_MS) {
    wsLastCheck = now;
    if (!wsClient.connected()) wsDrop();
  }
}
