# Smart Bus Stop Passenger Demand Detection System
Team IDF (B5AC6) - COMP6100001 Software Engineering

A camera on a Raspberry Pi counts people in a bus-stop waiting area. Counts are stored with
stop ID + timestamp, historical demand is analysed, and an Arduino-driven LCD shows
**current passengers / potential passengers / suggested wait**.

```
Camera -> [Pi] Detector -> Tracker ---INT-02 serial---> [Arduino] -> LCD + LED
                              |
                              +--INT-01 HTTP POST--> [Backend] Ingestion API -> SQLite
                              +<-INT-03 HTTP GET---- [Backend] Demand analysis + recommendation
```

Run every command below from the repository root (the folder that contains `backend/` and `pi/`).

## Layout
| Path | What it is | Workshop 3 component |
|---|---|---|
| `pi/detector.py` | NanoDet, HOG or YOLO person detection and duplicate removal | Passenger Detection Processor |
| `pi/counter.py` | anonymous tracking, confirmed entries and exits, boundary checks | Passenger Detection Processor |
| `pi/display.py` | serial protocol to Arduino with ACK/retry | INT-02 |
| `pi/uplink.py` | HTTP to backend, offline queue (max 100, retry 10 s) | INT-01, INT-03 |
| `pi/main.py` | main loop | Raspberry Pi |
| `backend/app.py` | Flask API | Data Ingestion API |
| `backend/db.py` | SQLite | Passenger Count Database |
| `backend/recommend.py` | time-weighted occupancy and arrivals per minute | Demand Analysis and Recommendation Service |
| `arduino/display/display.ino` | parses serial messages and drives the LCD and built-in LED | Arduino Controller + LCD |
| `tests/` | Python regression tests and an Uno firmware simulation | Workshops 4 and 5 |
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
Use Python 3.10+ in a fresh virtual environment. The backend upgrades existing SQLite databases
in place on startup. Use a separate database for synthetic demos and field measurements.
```bash
pip install -r requirements-backend.txt
python -m backend.app                # http://0.0.0.0:5000
```
Try: `curl "localhost:5000/api/recommendation?stop_id=STOP-B&current=3"`
Open `http://localhost:5000/` for the dashboard. Times are stored in UTC. Trends use UTC+7
(set `TZ_OFFSET_HOURS` to change). The dashboard buttons save count-only snapshots.
Set `BUS_DB` to select another database when running the server. The seeder accepts its
database path as the first positional argument, e.g. `python -m backend.seed_demo demo.db`.

## 2. Flash the Arduino
Arduino IDE -> Library Manager -> install **LiquidCrystal I2C** (Frank de Brabander) ->
open `arduino/display/display.ino` -> Upload.
Test without the Pi: open Serial Monitor at 9600 baud with "Newline" line ending, type
`DISP,12,5,3` -> LCD shows it and replies `ACK`. `DISP,12,NA,NA` shows NA.
Garbage returns `ERR` and the LCD keeps its last values. If the LCD is blank, try address `0x3F`.
For normal `DISP` traffic the Pi waits 500 ms for ACK, retries up to three times after
the first send, and logs a fault on exhaustion. ERR ends that request immediately.

### Workshop 5 status and recovery (CR-E03)

Use the Uno's built-in LED. With the Pi serial client closed, send each line in order.

| Serial input | Expected response and display | LED |
|---|---|---|
| `DISP,12,4,8` | ACK, current 12, potential 4, wait 8 min | Steady on |
| `DISP,abc,4,8` | ERR, previous values retained | Rapid, toggles every 100 ms |
| `LCD_OFF` | ACK and STATUS LCD_OFF, simulated display outage | Slow, toggles every 500 ms |
| `DISP,13,5,7` | ACK, values cached while the screen is off | Slow |
| `LCD_ON` | ACK and STATUS LCD_ON, restores 13, 5, 7 | Steady on |

A malformed command takes priority until the next valid command. Blinking uses `millis()`.
The controls simulate LCD unavailability. They do not diagnose a disconnected physical LCD.

## 3. Run the Pi code
```bash
pip install -r requirements-pi.txt
# edit pi/config.json: stop_id, backend_url, serial_port, roi
python -m pi.main --source 0 --show --no-serial --offline --queue-path demo-queue.json
python -m pi.main --source clip.mp4 --show --no-serial --offline --queue-path demo-queue.json
python -m pi.main                                           # real run on the Pi
```
The demo uses the whole camera image. Mount the webcam where heads, shoulders and
torsos are visible. Legs can be outside the frame. Try one person at the centre
and both edges, then two side by side. Overlap, glare and tight crops can cause
misses or extra detections. Check the actual view before measuring accuracy.

The default `nanodet` model runs offline with OpenCV DNN. Copy the whole `pi`
directory, including [the model and its license](pi/models/README.md). The detector
fits the full picture into a square, decodes person boxes and removes duplicates.
The demo ignores boxes shorter than 15% of the image height to limit small
background detections. Set `min_person_height` to 0 for distant passengers.
Scores of 0.4 and above qualify. NanoDet sends scores just below the cutoff
(at least 90% of it) to the live tracker for review.

The teal outline in the stream or `--show` is the counting area. Green boxes
qualify, orange boxes are outside or uncertain. Each dot marks the point being
tracked. The default `"count_anchor": "center"` uses the middle of the visible
box, even when it touches the bottom edge. Coordinates in `roi` are fractions
of the image width and height. To restore the previous ground-level zone in
`pi/config.json`, use `"count_anchor": "feet"` and
`"roi": [[0.05, 0.35], [0.95, 0.35], [0.95, 0.98], [0.05, 0.98]]`.
Old configs without `count_anchor` retain the bottom-centre rule.

The optional `yolo` detector needs `pip install ultralytics` and downloads
`yolov8n.pt` once. It falls back to the upright pedestrian detector `hog` if
unavailable. HOG uses a minimum confidence of at least 0.5. The startup log shows
which detector and counting point are in use.

The Pi matches each detection's counting point to a nearby point in the previous frame.
The distance limit is 75% of the larger box height. The default confirmation window is three
frames (`smoothing_frames`). A stable first observation sets the baseline. Confirmed crossings,
appearances inside and sustained disappearances change occupancy. Simultaneous entries and
exits are recorded even if the total stays constant. Tracks stay in RAM.
The tracker holds the last valid count on uncertain matches, invalid counts, camera read
failures and relevant low-confidence candidates between half the threshold and the threshold.
Look for `[review]` in the Pi log. Missed detections below that range, occlusion and abrupt
movement can still cause false transitions. Calibrate the camera and test in real conditions.

Video sharing defaults to off. `--stream` serves boxes on a blank background at port 8081.
Only `--stream --allow-camera` enables identifiable live images or snapshots. Neither option
saves frames to disk. Keep these unauthenticated services on a trusted network.

## 4. Tests
```bash
python -m unittest discover -s tests -t . -v
```
Install both requirements files to run the camera pipeline tests. To exercise the actual
compiled Uno firmware without hardware, install Arduino CLI and Node.js 20.19+ and run

```bash
arduino-cli core update-index
arduino-cli core install arduino:avr
arduino-cli lib install "LiquidCrystal I2C"
arduino-cli compile --fqbn arduino:avr:uno --output-dir build/uno arduino/display
npm install --no-save --package-lock=false avr8js@0.21.1
node tests/display_sim.cjs build/uno/display.ino.hex
```

The simulator covers RT-01 through RT-05, including serial replies, LCD character data,
pin 13 blink intervals, recovery with the latest values, malformed fields and the 0–100 range.

## 5. Camera accuracy test (NFR-01)
Photos named `..._n<count>.jpg` (e.g. `dim_n4.jpg`), then:
`python -m tools.accuracy_test photos/ --use-roi`

Record the number of photos, detector, lighting and crowd sizes. The tool reports mean
absolute error and percentage accuracy (one minus total absolute error divided by the
total manual count, floored at zero). Include empty and occupied scenes. The proposed
target is 90%. This measures individual frames. Also test actual crossings on video.

## 6. Observation records and demand (FR-02 to FR-04)

The Pi submits a baseline, confirmed changes and a heartbeat every 300 seconds of quiet
operation. Exposure accumulates between valid frames. Example `POST /api/counts` body

```json
{"stop_id":"STOP-A","count":5,"observed_at":"2026-12-15T00:15:00Z","entries":1,"exits":0,"observed_seconds":45.5,"event_id":"sample-1"}
```

Send the three movement fields together or omit them for old snapshots. A retry with the
same stop, event ID and data returns the original ID. The Pi keeps up to 100 records in
`queue.json`, dropping the oldest on overflow. It retries in the background every 10 seconds
and wakes on new events. Even `--offline` saves records for later upload. Use a separate
`--queue-path` for demos to keep synthetic records out of field measurements.
Recorded clips use processing time, so use a live camera when measuring arrival rates.

The hourly chart weights occupancy by recorded time, splitting intervals at hour boundaries.
An interval uses the count before its closing event. Arrival estimates use the same local
hour at the selected stop over the last 28 days. Set these environment variables on the server.

| Variable | Default | Meaning |
|---|---:|---|
| `TARGET_PASSENGERS` | 4 | Desired additional arrivals, 1–100 |
| `MAX_WAIT_MIN` | 5 | Maximum suggested wait, 1–99 minutes |
| `MIN_OBSERVATION_MINUTES` | 10 | Minimum measured time before suggesting a wait |

Divide confirmed entries by observed minutes. If the rate is zero or there is too little
observed time, both suggestions are NA. Otherwise divide the target by the rate and cap
the wait. The LCD rounds minutes up and expected arrivals down. For example, at 0.5
arrivals/min a target of 4 takes 8 minutes. With a 5-minute cap the estimate is 2.5
arrivals, shown as +2. The API also returns the fractional estimate. Validate these defaults
with an operator before using the advice in service.

For stops whose entire lookback contains only count snapshots, the original rule remains
available. It requires 10 same-hour samples, subtracts current occupancy from the average
and assigns 30 seconds per potential passenger up to the cap. The dashboard labels the
method. Once tracked data is present, snapshots never substitute for a missing arrival rate.

## 7. Field verification

| Check | Procedure and evidence |
|---|---|
| TC-01–03 | Start with four people, add one, check LCD and database. Test boundary and uncertain frames. Save the review logs. |
| TC-04 | Stop the backend during several changes. Confirm local counts, NA advice and ordered delivery on recovery. Compare unique stored events with events generated. Check missing ACK logging separately. |
| TC-05 / AC-04 | With LCD on and real serial enabled, trigger at least 20 valid changes and stop with Ctrl+C. The Pi summarizes detected-change-to-ACK timings. Failed ACKs count as misses. Verify the physical screen separately. At least 19 of 20 changes must appear within 2 seconds. |
| TC-06 | Ask a driver or approved proxy to interpret all three values and NA. Record misunderstandings and feedback on the recommendation. |
| RT-01–05 | Repeat the Workshop 5 table on hardware. Check steady, slow and rapid indications and recovery. |

Automated tests and simulator traces do not establish field accuracy, real LCD latency or driver usability.
