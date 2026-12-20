# Jordanian License Plate Garage Opener

Reads Jordanian license plates from a camera and opens a garage door when the plate is on an allow-list.


https://github.com/user-attachments/assets/ed0a4559-6ec3-4e46-a649-dbf82f988c56


**Pipeline:** camera frame → YOLO plate detector → crop → EasyOCR (digits only) → vote across frames → match against `plates.txt` → pulse a Sonoff MINI-D relay through the eWeLink cloud API.

> **Safety:** this controls a physical door. Keep the opener's own safety sensors working, wire the relay across the opener's push-button terminals (dry contact, never mains), and always test in dry-run mode first. Plates are public, so a photo of an allowed plate could fool the system.

## Project files

| File | Purpose |
|---|---|
| `garage.py` | Main script: detection, OCR, voting, door trigger |
| `login_ewelink.py` | eWeLink login, token handling, device list/status, relay pulse |
| `plates.txt` | Allowed plates, one per line (not committed) |
| `weights/best.pt` | YOLO plate detector weights (not committed, bring your own) |
| `ewelink_token.json` | Saved eWeLink token, created by the login step (never commit) |
| `logs/` | Saved plate crops and `reads.csv`, created automatically (not committed) |

## 1. Install

Requires Python 3.10 or newer.

```bash
git clone https://github.com/real-MBS/Jordanian-Licence-Plate-Detection.git
cd Jordanian-Licence-Plate-Detection

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

`requirements.txt` contains `ultralytics`, `easyocr`, `opencv-python` and `requests`. On a machine with no display, use `opencv-python-headless` instead of `opencv-python`.

## 2. Add your model and plates

Put your YOLO plate detector at `weights/best.pt`. The weights are not in this repo.

Create `plates.txt` with one allowed plate per line. Dashes and spaces are ignored, and lines starting with `#` are comments.

```
# code-serial
22-24093
77-7140
```

Two layouts are supported: two-row plates (code on top, serial below) and single-row plates (`77-7140`). The script reads the digits only and ignores the Arabic text and "JORDAN".

## 3. Test detection (does not touch the door)

On a single image:

```bash
python garage.py --image "your_image.png"
```

It prints the detected plate, the OCR confidence and whether it is in your list, and saves `debug_crop.jpg` and `debug_crop_processed.jpg` so you can see what the OCR sees.

On a video file:

```bash
python garage.py --source "path/to/video.mp4" --show
```

On a webcam:

```bash
python garage.py --source 0 --show
```

Press `q` in the video window to quit. Without `--arm`, matches are only printed as `MATCH ... (dry run)`.

## 4. Connect the eWeLink relay

Create an OAuth2.0 app in the [eWeLink developer center](https://dev.ewelink.cc) with the redirect URL `https://127.0.0.1`. Then open `login_ewelink.py` and set your values:

```python
APP_ID = "your-app-id"
DEVICE_ID = "your-device-id"
```

Set the app secret as an environment variable. Never put it in the code or commit it.

```bash
export EWELINK_APP_SECRET="your-app-secret"          # Linux / macOS
$env:EWELINK_APP_SECRET="your-app-secret"            # Windows PowerShell
set EWELINK_APP_SECRET=your-app-secret               # Windows cmd
```

Log in once to create the token file:

```bash
python login_ewelink.py login
```

1. Open the printed URL in a browser and log in with your eWeLink account.
2. The browser lands on `https://127.0.0.1/?code=XXXX&region=eu` and shows a connection error. That is expected. Copy the `code` and `region` from the address bar.
3. Within about 30 seconds, run:

```bash
python login_ewelink.py token XXXX eu
```

You should see `Token saved.` The access token lasts 30 days and is refreshed automatically each time the script runs.

Useful commands:

```bash
python login_ewelink.py list      # list your devices (find the device ID, check it is online)
python login_ewelink.py status    # show the relay's current state
python login_ewelink.py           # pulse the relay once (opens/closes the door)
```

Run the last command on its own first and confirm the relay clicks before connecting it to the camera.

## 5. Run with a camera

Phone as a camera (Android, "IP Webcam" app): start the server, then use the address the app shows with `/video` at the end.

```bash
python garage.py --source http://PHONE_IP:8080/video --show
```

RTSP IP camera:

```bash
python garage.py --source rtsp://user:pass@CAMERA_IP:554/stream --show
```

Run dry first and check the reads:

```bash
python garage.py --source <camera>
```

When the logs look good, go live:

```bash
python garage.py --source <camera> --arm
```

### Options

| Flag | Meaning |
|---|---|
| `--image PATH` | Run once on a still image, never opens the door |
| `--source X` | Camera index (`0`), video file, HTTP or RTSP URL |
| `--arm` | Actually trigger the relay. Without it, nothing is opened |
| `--show` | Show the video window with the plate box |

## 6. How it decides to open

- YOLO must detect a plate, and the plate box must be at least `MIN_PLATE_W` pixels wide (ignores far-away cars).
- EasyOCR reads the crop, and the result must reach `OCR_CONF`.
- The same plate must appear in `VOTE_NEEDED` of the last `VOTE_WINDOW` reads (default 3 of 5).
- The plate must be in `plates.txt`.
- After a trigger, everything is ignored for `COOLDOWN_S` seconds (default 60). The relay is a toggle, so this stops the door from opening and then closing on the car.

Tune these constants at the top of `garage.py`. In particular, set `MIN_PLATE_W` from a real frame at the point where you want the door to open.

## 7. Logs

Every accepted read is saved to `logs/` as a cropped image, and a line is added to `logs/reads.csv` (time, plate, confidence, matched, image path). Review these after a dry run to measure accuracy and to collect images for fine-tuning the detector. Clean the folder out periodically, since it grows with every read.

## Troubleshooting

| Problem | Fix |
|---|---|
| `FileNotFoundError: ewelink_token.json` | Run the `login` and `token` steps first |
| `Token error` during `token` | The code expired (about 30 s). Repeat `login` and try again faster |
| `{'error': 4002}` when pulsing | Device offline, wrong `DEVICE_ID`, or wrong payload. Check `list` and `status`. The MINI-D expects the `switches` format |
| `Refresh failed, re-run login` | The refresh token expired. Repeat the login steps |
| `No route to host` for the phone camera | Phone and PC must be on the same Wi-Fi (no guest network). Test the URL in a browser first |
| Wrong or extra digits | Improve lighting and camera angle, check `debug_crop_processed.jpg`, run in dry mode and review `logs/` |
| `mjpeg overread` / Qt font warnings | Harmless messages from the video stream and preview window |

## Security notes

- Keep `EWELINK_APP_SECRET` and `ewelink_token.json` private. The token file controls every device on your account.
- Do not commit `plates.txt`, `logs/`, videos, or any images of real plates or cars.
- Run dry first, and keep the opener's own safety sensors working.
