"""Raspberry Pi -> Arduino link (INT-02).

Protocol (one line, '\n' terminated):   DISP,<current>,<potential>,<wait_min>
  integers; the literal NA means "unknown".  Arduino answers ACK or ERR.
No ACK within 500 ms -> retry up to 3 times, then log "display fault".
"""
import threading
import time

ACK_TIMEOUT_S = 0.5
MAX_ATTEMPTS = 4  # first transmission plus three retries


def format_disp(current, potential, wait_min):
    def f(v):
        return "NA" if v is None else str(int(v))

    return f"DISP,{f(current)},{f(potential)},{f(wait_min)}\n"


class ArduinoDisplay:
    def __init__(self, port="/dev/ttyACM0", baud=9600, enabled=True):
        self.port, self.baud, self.enabled = port, baud, enabled
        self.ser = None
        self.lock = threading.Lock()  # main loop and uplink thread both write

    def _open(self):
        import serial  # pip install pyserial

        self.ser = serial.Serial(self.port, self.baud, timeout=ACK_TIMEOUT_S,
                                 write_timeout=ACK_TIMEOUT_S)
        time.sleep(2.0)  # Arduino Uno resets when the port opens

    def connect(self):
        """Allow the board to reset before timing the first occupancy change."""
        if self.enabled:
            try:
                self._open()
            except Exception as exc:
                print(f"[display] display fault: {exc}")

    def show(self, current, potential=None, wait_min=None):
        """Send values to the LCD. Returns True if the Arduino acknowledged."""
        line = format_disp(current, potential, wait_min)
        if not self.enabled:
            print(f"[LCD] {line.strip()}")
            return True
        with self.lock:
            try:
                if self.ser is None:
                    self._open()
                for attempt in range(1, MAX_ATTEMPTS + 1):
                    self.ser.reset_input_buffer()
                    self.ser.write(line.encode("ascii"))
                    reply = self.ser.readline().decode("ascii", "ignore").strip()
                    if reply == "ACK":
                        return True
                    if reply == "ERR":
                        print(f"[display] Arduino rejected message: {line.strip()}")
                        return False
                    print(f"[display] no ACK (attempt {attempt}/{MAX_ATTEMPTS})")
                print("[display] display fault")
            except Exception as exc:
                self.close()
                print(f"[display] display fault: {exc}")
            return False

    def close(self):
        if self.ser is not None:
            self.ser.close()
            self.ser = None
