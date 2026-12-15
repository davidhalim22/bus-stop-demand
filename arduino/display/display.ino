/*
  Smart Bus Stop - Arduino LCD Controller (INT-02)

  Receives one line from the Raspberry Pi over USB serial (9600 baud):
      DISP,<current>,<potential>,<wait_min>\n    e.g. DISP,12,5,3  or  DISP,12,NA,NA
      WAIT,<current>,<potential>,<seconds>\n     e.g. WAIT,12,4,239 or WAIT,12,4,0
  and shows it on a 16x2 I2C LCD:
      Now:12 Soon:+5
      Wait: 3 min
  Replies "ACK\n" if valid, "ERR\n" if not (LCD keeps its last valid values).
  LCD_OFF / LCD_ON simulate loss and recovery of the display. LED_BUILTIN
  stays on normally, blinks slowly while degraded and rapidly on bad input.
  The Arduino does NO detection and NO decision making - it only parses and displays.

  Wiring (I2C LCD): GND->GND, VCC->5V, SDA->A4, SCL->A5   (Uno/Nano)
  Library: "LiquidCrystal I2C" by Frank de Brabander (Library Manager)
  If the screen stays blank try address 0x3F instead of 0x27.
*/
#include <Wire.h>
#include <LiquidCrystal_I2C.h>

LiquidCrystal_I2C lcd(0x27, 16, 2);

const int  MAX_LINE = 40;
const long NA_VALUE = -1;      // internal marker for "NA"

char lineBuf[MAX_LINE];
int  lineLen = 0;
bool overflow = false;
bool lcdAvailable = true;
bool invalidInput = false;
bool haveValues = false;
bool countdown = false;
long lastCurrent, lastPotential, lastWait;
unsigned long lastBlink = 0;
bool ledOn = true;

void updateStatus() {
  unsigned long interval = invalidInput ? 100UL : (lcdAvailable ? 0UL : 500UL);
  unsigned long now = millis();
  if (interval == 0) {
    ledOn = true;
  } else if (now - lastBlink >= interval) {
    ledOn = !ledOn;
    lastBlink = now;
  }
  digitalWrite(LED_BUILTIN, ledOn ? HIGH : LOW);
}

// ---------- LCD helpers ----------
void printRow(byte row, const char* text) {
  char padded[17];
  snprintf(padded, sizeof(padded), "%-16s", text);   // pad with spaces to clear old text
  lcd.setCursor(0, row);
  lcd.print(padded);
}

void showValues(long current, long potential, long waitMin) {
  char row0[17], row1[17], pot[8], wait[8];

  if (potential == NA_VALUE) strcpy(pot, "NA");
  else snprintf(pot, sizeof(pot), "+%ld", potential);

  if (waitMin == NA_VALUE) strcpy(wait, "NA");
  else snprintf(wait, sizeof(wait), "%ld min", waitMin);

  if (current == NA_VALUE) snprintf(row0, sizeof(row0), "Now:NA Soon:%s", pot);
  else if (current == 100 && potential == 100)
    snprintf(row0, sizeof(row0), "Now:100 Soon+100");
  else snprintf(row0, sizeof(row0), "Now:%ld Soon:%s", current, pot);
  if (!countdown) snprintf(row1, sizeof(row1), "Wait: %s", wait);
  else if (waitMin == 0) strcpy(row1, "Wait complete");
  else snprintf(row1, sizeof(row1), "Wait: %02ld:%02ld", waitMin / 60, waitMin % 60);

  printRow(0, row0);
  printRow(1, row1);
}

// ---------- parsing ----------
// Field is either "NA" or an integer in [lo, hi]. Returns false if invalid.
bool parseField(const char* tok, long lo, long hi, long &out) {
  if (tok == NULL || *tok == '\0') return false;
  if (strcmp(tok, "NA") == 0) { out = NA_VALUE; return true; }
  long v = 0;
  for (; *tok; ++tok) {
    if (*tok < '0' || *tok > '9') return false;
    v = v * 10 + (*tok - '0');
    if (v > hi) return false;
  }
  if (v < lo) return false;
  out = v;
  return true;
}

bool handleLine(char* line) {
  if (strcmp(line, "LCD_OFF") == 0) {
    if (lcdAvailable) lcd.noDisplay();
    lcdAvailable = false;
    return true;
  }
  if (strcmp(line, "LCD_ON") == 0) {
    lcdAvailable = true;
    if (haveValues) showValues(lastCurrent, lastPotential, lastWait);
    lcd.display();
    return true;
  }
  // strtok_r skips empty fields, so reject them before tokenizing.
  if (!*line || *line == ',' || line[strlen(line)-1] == ',' || strstr(line, ",,"))
    return false;
  char* save;
  char* cmd = strtok_r(line, ",", &save);
  if (cmd == NULL) return false;
  bool timed = strcmp(cmd, "WAIT") == 0;
  if (!timed && strcmp(cmd, "DISP") != 0) return false;

  long current, potential, waitMin;
  if (!parseField(strtok_r(NULL, ",", &save), 0, 100, current))    return false;
  if (!parseField(strtok_r(NULL, ",", &save), 0, 100, potential))  return false;
  if (!parseField(strtok_r(NULL, ",", &save), 0, timed ? 300 : 99, waitMin)) return false;
  if (timed && waitMin == NA_VALUE) return false;
  if (strtok_r(NULL, ",", &save) != NULL) return false;            // too many fields

  lastCurrent = current;
  lastPotential = potential;
  lastWait = waitMin;
  countdown = timed;
  haveValues = true;
  if (lcdAvailable) showValues(current, potential, waitMin);
  return true;
}

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  updateStatus();
  Serial.begin(9600);
  lcd.init();
  lcd.backlight();
  printRow(0, "Bus stop monitor");
  printRow(1, "Waiting for Pi..");
}

void loop() {
  updateStatus();
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n') {
      if (lineLen && lineBuf[lineLen-1] == '\r') --lineLen;
      lineBuf[lineLen] = '\0';
      bool control = !strncmp(lineBuf, "LCD_", 4);
      bool ok = !overflow && handleLine(lineBuf);
      invalidInput = !ok;
      updateStatus();
      Serial.println(ok ? "ACK" : "ERR");
      if (ok && control) Serial.println(lcdAvailable ? "STATUS LCD_ON" : "STATUS LCD_OFF");
      lineLen = 0;
      overflow = false;
    } else if (c != '\0' && lineLen < MAX_LINE - 1) {
      lineBuf[lineLen++] = c;
    } else {
      overflow = true;           // line too long -> rejected at newline
    }
  }
}
