/*
  Smart Bus Stop - Arduino LCD Controller (INT-02)

  Receives one line from the Raspberry Pi over USB serial (9600 baud):
      DISP,<current>,<potential>,<wait_min>\n    e.g. DISP,12,5,3  or  DISP,12,NA,NA
  and shows it on a 16x2 I2C LCD:
      Now:12 Soon:+5
      Wait: 3 min
  Replies "ACK\n" if valid, "ERR\n" if not (LCD keeps its last valid values).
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
  else                     snprintf(row0, sizeof(row0), "Now:%ld Soon:%s", current, pot);
  snprintf(row1, sizeof(row1), "Wait: %s", wait);

  printRow(0, row0);
  printRow(1, row1);
}

// ---------- parsing ----------
// Field is either "NA" or an integer in [lo, hi]. Returns false if invalid.
bool parseField(const char* tok, long lo, long hi, long &out) {
  if (tok == NULL || *tok == '\0') return false;
  if (strcmp(tok, "NA") == 0) { out = NA_VALUE; return true; }
  char* end;
  long v = strtol(tok, &end, 10);
  if (*end != '\0' || v < lo || v > hi) return false;
  out = v;
  return true;
}

bool handleLine(char* line) {
  char* save;
  char* cmd = strtok_r(line, ",", &save);
  if (cmd == NULL || strcmp(cmd, "DISP") != 0) return false;

  long current, potential, waitMin;
  if (!parseField(strtok_r(NULL, ",", &save), 0, 100, current))    return false;
  if (!parseField(strtok_r(NULL, ",", &save), 0, 99,  potential))  return false;
  if (!parseField(strtok_r(NULL, ",", &save), 0, 99,  waitMin))    return false;
  if (strtok_r(NULL, ",", &save) != NULL) return false;            // too many fields

  showValues(current, potential, waitMin);
  return true;
}

void setup() {
  Serial.begin(9600);
  lcd.init();
  lcd.backlight();
  printRow(0, "Bus stop monitor");
  printRow(1, "Waiting for Pi..");
}

void loop() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      lineBuf[lineLen] = '\0';
      bool ok = !overflow && handleLine(lineBuf);
      Serial.println(ok ? "ACK" : "ERR");
      lineLen = 0;
      overflow = false;
    } else if (lineLen < MAX_LINE - 1) {
      lineBuf[lineLen++] = c;
    } else {
      overflow = true;           // line too long -> rejected at newline
    }
  }
}