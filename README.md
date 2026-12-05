# Smart Bus Stop Passenger Demand Detection System
Team IDF (B5AC6) - COMP6100001 Software Engineering

A camera on a Raspberry Pi counts people in a bus-stop waiting area. Counts are stored with
stop ID + timestamp, historical demand is analysed, and an Arduino-driven LCD shows
**current passengers / potential passengers / suggested wait**.

```
Camera -> [Pi] Detector -> Counter ---INT-02 serial---> [Arduino] -> LCD
                              |
                              +--INT-01 HTTP POST--> [Backend] Ingestion API -> SQLite
                              +<-INT-03 HTTP GET---- [Backend] Demand analysis + recommendation
```

Run every command below from the repository root (the folder that contains `backend/` and `pi/`).

## Layout
| Path | What it is | Workshop 3 component |
|---|---|---|
| `pi/detector.py` | HOG / YOLO person detection, duplicate removal | Passenger Detection Processor |
| `pi/counter.py` | counts people inside the waiting-area polygon, smoothing, change events | Passenger Detection Processor |
| `pi/display.py` | serial protocol to Arduino with ACK/retry | INT-02 |
| `pi/uplink.py` | HTTP to backend, offline queue (max 100, retry 10 s) | INT-01, INT-03 |
| `pi/main.py` | main loop | Raspberry Pi |
| `backend/app.py` | Flask API | Data Ingestion API |
| `backend/db.py` | SQLite | Passenger Count Database |
| `backend/recommend.py` | trend + waiting-time rule | Demand Analysis and Recommendation Service |
| `arduino/display/display.ino` | parses `DISP,...` and drives the LCD | Arduino Controller + LCD |
| `tinkercad/sim.ino` | all-in-one Arduino simulation for Tinkercad (buttons stand in for the camera) | - |
| `tests/` | 20 automated tests | Workshop 4 test design |
| `tools/accuracy_test.py` | NFR-01 camera accuracy check | - |

## Hardware
```
USB webcam --USB--> Raspberry Pi --USB cable--> Arduino Uno --4 wires--> I2C LCD
```
- LCD to Arduino Uno: GND to GND, VCC to 5V, SDA to A4, SCL to A5.
- Arduino USB goes into a Pi USB port (power + serial). It appears as `/dev/ttyACM0`;
  run `sudo usermod -aG dialout $USER` and reboot so Python may open it.
- Use a USB webcam. A Pi Camera Module would need `picamera2`, which this code does not use.

## 1. Run the backend (laptop or the Pi itself)
```bash
pip install -r requirements-backend.txt
python -m backend.seed_demo          # optional: fake history so the recommendation has data
python -m backend.app                # http://0.0.0.0:5000
```
Try: `curl "localhost:5000/api/recommendation?stop_id=STOP-B&current=3"`
Times are stored in UTC; trends use UTC+7 (set `TZ_OFFSET_HOURS` to change).

## 2. Flash the Arduino
Arduino IDE -> Library Manager -> install **LiquidCrystal I2C** (Frank de Brabander) ->
open `arduino/display/display.ino` -> Upload.
Test without the Pi: open Serial Monitor at 9600 baud with "Newline" line ending, type
`DISP,12,5,3` -> LCD shows it and replies `ACK`. `DISP,12,NA,NA` shows NA.
Garbage returns `ERR` and the LCD keeps its last values. If the LCD is blank, try address `0x3F`.

## 3. Run the Pi code
```bash
pip install -r requirements-pi.txt
# edit pi/config.json: stop_id, backend_url, serial_port, roi
python -m pi.main --source 0 --show --no-serial --offline   # laptop webcam test, no hardware
python -m pi.main --source clip.mp4 --show --no-serial      # test on a recorded video
python -m pi.main                                           # real run on the Pi
```
`--show` draws the waiting area (green) and detections. Edit `roi` in `config.json`
(corners as fractions of the frame, x then y) until the green box matches the real waiting area.
Detector: `"detector": "hog"` works with no downloads; `"yolo"` (needs `pip install ultralytics`,
downloads `yolov8n.pt` once) is far more accurate. Use YOLO for the NFR-01 test and demo.
If YOLO is not installed it falls back to HOG automatically.

## 4. Tests
```bash
python -m unittest discover -s tests -t . -v
```
Covers: record validation (400s), store/retrieve, known dataset -> expected wait, NA with no history,
wait cap, trend averages, ROI counting, flicker rejection, duplicate-box removal, offline queue
(10 events while offline -> all 10 delivered in order), queue cap, queue surviving a restart.

## 5. Camera accuracy test (NFR-01)
Photos named `..._n<count>.jpg` (e.g. `dim_n4.jpg`), then:
`python -m tools.accuracy_test photos/ --detector yolo --use-roi`

## Testing without hardware
- **Tinkercad:** `tinkercad/sim.ino` runs on one Arduino Uno + I2C LCD + 3 buttons + 1 pot.
  Buttons D2/D3 act as "person enters/leaves", D4 toggles the backend online/offline, A0 picks the hour.
  It reproduces the LCD output, `NA` handling, the waiting-time rule and the offline queue.
  It does NOT test the Python code or person detection.
- **Laptop:** the whole `pi/` code runs on a normal computer with a video file (see section 3).
- **Not testable before the hardware arrives:** the live Pi-to-Arduino serial link and camera speed on the Pi.

## The waiting-time rule (FR-04) - assumptions, edit in `backend/recommend.py`
Same local hour over the last 28 days -> mean count (needs >= 10 records, else NA) ->
`potential = max(0, round(mean - current))` -> `wait = min(5, ceil(potential * 30 s / 60))` minutes.
The 30 s per passenger and 5 min cap are placeholders. Validate them with a driver interview.
`tinkercad/sim.ino` repeats this rule in C++, so change both if you change one.

## Known limits
- Privacy: frames are processed in memory only; nothing but integers + timestamps leaves the Pi.
- No authentication on the API (prototype, local network only).
- Records are written on every change plus a heartbeat every 5 min (`heartbeat_seconds`), so quiet
  periods still appear in the history.