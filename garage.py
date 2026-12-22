"""
Garage ALPR: YOLO plate detect -> crop -> EasyOCR -> vote -> match DB -> pulse relay.

Setup:
    pip install ultralytics easyocr opencv-python requests
    export EWELINK_APP_SECRET="..."
    put allowed plates in plates.txt, one per line

Usage:
    python garage.py --image "image.png"        # test on a still image, never opens the door
    python garage.py --source 0                 # webcam, dry run (logs only)
    python garage.py --source rtsp://... --arm  # live: actually opens the door
    add --show to see the video window
"""
import argparse, csv, os, threading, time
from collections import deque
from datetime import datetime

import cv2
import easyocr
from ultralytics import YOLO

# ---------------- settings ----------------
WEIGHTS = "weights/best.pt"
PLATES_FILE = "plates.txt"
DET_CONF = 0.25            # YOLO confidence needed to consider a plate
OCR_CONF = 0.4            # min average OCR confidence to count a read
MIN_PLATE_W = 120         # plate box width in pixels; ignores cars far away
PROCESS_EVERY = 3         # run detection on every Nth frame
VOTE_WINDOW = 5           # look at the last N reads...
VOTE_NEEDED = 3           # ...and require this many identical ones
COOLDOWN_S = 60           # seconds to ignore everything after a trigger
# ALLOWLIST = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ
ALLOWLIST = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"  # EasyOCR allowlist for plate chars
LOG_DIR = "logs"

# Common OCR confusions, applied to both the DB and the reads so they compare equal.
CONFUSIONS = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                            "Z": "2", "S": "5", "B": "8"})


def normalize(text: str) -> str:
    t = "".join(c for c in text.upper() if c.isalnum())
    return t.translate(CONFUSIONS)


def load_db():
    if not os.path.exists(PLATES_FILE):
        open(PLATES_FILE, "w").write("# one plate per line\n")
    with open(PLATES_FILE) as f:
        return {normalize(l) for l in f if l.strip() and not l.startswith("#")}


def preprocess(crop):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    h = gray.shape[0]
    if h < 100:  # upscale small plates
        scale = 100 / h
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return clahe.apply(gray)


# def read_plate(reader, crop):
#     """Returns (normalized_text, avg_confidence) or (None, 0)."""
#     img = preprocess(crop)
#     results = reader.readtext(
#     img, allowlist=ALLOWLIST, detail=1, paragraph=False,
#     decoder="beamsearch", beamWidth=10,
#     text_threshold=0.5, low_text=0.3, mag_ratio=2.0,
#     width_ths=0.9,   # merges digit groups split by the dash instead of treating them as separate words
# )
#     if not results:
#         return None, 0.0
#     results.sort(key=lambda r: r[0][0][0])  # left to right
#     text = "".join(r[1] for r in results)
#     conf = sum(r[2] for r in results) / len(results)
#     text = normalize(text)
#     return (text or None), conf
def read_plate(reader, crop, debug=False):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    if gray.shape[0] < 100:
        s = 100 / gray.shape[0]
        gray = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)

    # letters are allowed so junk (JORDAN, border, emblem) can be read as letters and dropped
    res = reader.readtext(gray, allowlist="0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                          detail=1, paragraph=False, width_ths=0.7)
    if debug:
        print("raw:", [(t, round(c, 2)) for _, t, c in res])

    items = []
    for box, text, conf in res:
        t = text.upper()
        if conf < 0.3 or not any(ch.isdigit() for ch in t):
            continue                                    # no digits at all: ignore the box
        t = t.replace("O", "0").replace("I", "1")       # only fix confusions inside digit boxes
        digits = "".join(ch for ch in t if ch.isdigit())
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        items.append({"t": digits, "c": conf, "x": min(xs),
                      "yc": sum(ys) / len(ys), "h": max(ys) - min(ys)})
    if not items:
        return None, 0.0

    # keep only the tall boxes (plate digits are the largest text)
    hmax = max(i["h"] for i in items)
    items = [i for i in items if i["h"] >= 0.6 * hmax]

    # group into rows by vertical position
    items.sort(key=lambda i: i["yc"])
    rows = [[items[0]]]
    for it in items[1:]:
        if abs(it["yc"] - rows[-1][-1]["yc"]) < 0.6 * hmax:
            rows[-1].append(it)
        else:
            rows.append([it])

    # top to bottom, left to right
    text, confs = "", []
    for r in rows:
        r.sort(key=lambda i: i["x"])
        text += "".join(i["t"] for i in r)
        confs += [i["c"] for i in r]

    if debug:
        print("rows:", [[i["t"] for i in r] for r in rows])
    if not (5 <= len(text) <= 8):
        return None, 0.0
    return text, sum(confs) / len(confs)


def best_plate_box(model, frame):
    res = model(frame, conf=DET_CONF, verbose=False)[0]
    best = None
    for b in res.boxes:
        x1, y1, x2, y2 = map(int, b.xyxy[0])
        if best is None or (x2 - x1) > (best[2] - best[0]):
            best = (x1, y1, x2, y2)
    return best


def crop_with_padding(frame, box, pad=0.08):
    x1, y1, x2, y2 = box
    h, w = frame.shape[:2]
    px, py = int((x2 - x1) * pad), int((y2 - y1) * pad)
    return frame[max(0, y1 - py):min(h, y2 + py), max(0, x1 - px):min(w, x2 + px)]


def log_read(crop, text, conf, matched):
    os.makedirs(LOG_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = os.path.join(LOG_DIR, f"{ts}_{text}.jpg")
    cv2.imwrite(path, crop)
    new = not os.path.exists(os.path.join(LOG_DIR, "reads.csv"))
    with open(os.path.join(LOG_DIR, "reads.csv"), "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "plate", "conf", "matched", "image"])
        w.writerow([datetime.now().isoformat(timespec="seconds"), text, f"{conf:.2f}", matched, path])


def open_door():
    from login_ewelink import pulse  # imported lazily so --image tests don't need the secret
    threading.Thread(target=pulse, daemon=True).start()


def run_image(path, model, reader, db):
    frame = cv2.imread(path)
    box = best_plate_box(model, frame)
    if not box:
        print("No plate detected.")
        return
    crop = crop_with_padding(frame, box)
    text, conf = read_plate(reader, crop)
    print(f"box={box} width={box[2]-box[0]}px plate={text} conf={conf:.2f} in_db={text in db}")
    cv2.imwrite("debug_crop.jpg", crop)
    cv2.imwrite("debug_crop_processed.jpg", preprocess(crop))


def run_stream(source, arm, show, model, reader, db):
    cap = cv2.VideoCapture(int(source) if str(source).isdigit() else source)
    reads = deque(maxlen=VOTE_WINDOW)
    last_trigger = 0.0
    n = 0
    print(f"Running. {len(db)} plates loaded. Armed: {arm}")
    while True:
        ok, frame = cap.read()
        if not ok:
            print("Frame grab failed, retrying...")
            time.sleep(1)
            cap.release()
            cap = cv2.VideoCapture(int(source) if str(source).isdigit() else source)
            continue
        n += 1
        box = None
        if n % PROCESS_EVERY == 0 and time.time() - last_trigger > COOLDOWN_S:
            box = best_plate_box(model, frame)
            if box and (box[2] - box[0]) >= MIN_PLATE_W:
                crop = crop_with_padding(frame, box)
                text, conf = read_plate(reader, crop)
                if text and conf >= OCR_CONF:
                    reads.append(text)
                    matched = text in db
                    log_read(crop, text, conf, matched)
                    print(f"read={text} conf={conf:.2f} in_db={matched}")
                    if reads.count(text) >= VOTE_NEEDED and matched:
                        print(f"MATCH {text}", "-> opening" if arm else "(dry run)")
                        if arm:
                            open_door()
                        last_trigger = time.time()
                        reads.clear()
            elif not box:
                reads.clear() if len(reads) and n % (PROCESS_EVERY * 10) == 0 else None
        if show:
            if box:
                cv2.rectangle(frame, box[:2], box[2:], (0, 255, 0), 2)
            cv2.imshow("garage", frame)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--image")
    ap.add_argument("--source", default="0")
    ap.add_argument("--arm", action="store_true", help="actually trigger the door")
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()

    model = YOLO(WEIGHTS)
    reader = easyocr.Reader(["en"], gpu=True)
    db = load_db()

    if a.image:
        run_image(a.image, model, reader, db)
    else:
        run_stream(a.source, a.arm, a.show, model, reader, db)
