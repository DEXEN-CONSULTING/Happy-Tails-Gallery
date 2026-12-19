import argparse
import base64
import csv
import getpass
import hashlib
import html
import io
import json
import sys
from pathlib import Path

import numpy as np
import requests
from PIL import Image, ImageOps

PHOTO_TYPES = {".jpg", ".jpeg", ".png"}
DOG_CLASS = 16
EMBED_MODEL = "facebook/dinov2-small"
DETECT_MODEL = "yolov8n.pt"


class Recognizer:
    def __init__(self):
        import torch
        from transformers import AutoImageProcessor, AutoModel
        from ultralytics import YOLO

        self.torch = torch
        self.detector = YOLO(DETECT_MODEL)
        self.processor = AutoImageProcessor.from_pretrained(EMBED_MODEL)
        self.model = AutoModel.from_pretrained(EMBED_MODEL).eval()

    def dogs(self, image: Image.Image, confidence: float):
        result = self.detector.predict(image, classes=[DOG_CLASS], conf=confidence, verbose=False)[0]
        crops = []
        for left, top, right, bottom in result.boxes.xyxy.tolist():
            margin_x, margin_y = (right - left) * 0.08, (bottom - top) * 0.08
            crops.append(image.crop((max(0, left - margin_x), max(0, top - margin_y), min(image.width, right + margin_x), min(image.height, bottom + margin_y))))
        if not crops:
            return np.zeros((0, 384), dtype=np.float32)
        with self.torch.no_grad():
            output = self.model(**self.processor(images=crops, return_tensors="pt"))
        vectors = output.last_hidden_state[:, 0].numpy()
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def open_photo(path: Path):
    image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    image.thumbnail((1280, 1280))
    return image


def sign_in(url: str):
    session = requests.Session()
    response = session.post(f"{url}/login", data={"password": getpass.getpass("Happy Tails password: ")}, allow_redirects=False, timeout=30)
    if response.status_code != 303:
        sys.exit("That password didn't work.")
    return session


def scan(args):
    out = Path(args.out)
    (out / "thumbs").mkdir(parents=True, exist_ok=True)
    done_path = out / "scan.jsonl"
    done = {}
    if done_path.exists():
        for line in done_path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            done[row["file"]] = row
    files = sorted(path for path in Path(args.photos).rglob("*") if path.suffix.lower() in PHOTO_TYPES and not path.name.startswith("."))
    print(f"{len(files)} photos found, {len(done)} already scanned")
    recognizer = Recognizer()
    with done_path.open("a", encoding="utf-8") as log:
        for number, path in enumerate(files, start=1):
            if str(path) in done:
                continue
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            try:
                image = open_photo(path)
            except OSError:
                print(f"Skipped {path.name}: not a readable photo")
                continue
            thumb = image.copy()
            thumb.thumbnail((240, 240))
            thumb.save(out / "thumbs" / f"{digest}.jpg", quality=80)
            vectors = recognizer.dogs(image, args.confidence)
            row = {"file": str(path), "sha256": digest, "vectors": [base64.b64encode(vector.astype(np.float32).tobytes()).decode() for vector in vectors]}
            log.write(json.dumps(row) + "\n")
            log.flush()
            done[row["file"]] = row
            print(f"[{number}/{len(files)}] {path.name}: {len(vectors)} dog(s)")
    rows = [row for row in done.values() if Path(row["file"]).exists()]
    unique = {}
    for row in rows:
        unique.setdefault(row["sha256"], row)
    rows = list(unique.values())
    crops = [(row, np.frombuffer(base64.b64decode(vector), dtype=np.float32)) for row in rows for vector in row["vectors"]]
    if len(crops) < 2:
        sys.exit("Not enough dogs found to group. Check the folder or lower --confidence.")
    from sklearn.cluster import AgglomerativeClustering

    matrix = np.stack([vector for _, vector in crops])
    labels = AgglomerativeClustering(n_clusters=None, metric="cosine", linkage="average", distance_threshold=args.threshold).fit_predict(matrix)
    groups = {}
    for (row, _), label in zip(crops, labels):
        groups.setdefault(int(label), {"rows": {}, "vectors": []})
        groups[int(label)]["rows"][row["sha256"]] = row
    for (_, vector), label in zip(crops, labels):
        groups[int(label)]["vectors"].append(vector)
    ordered = sorted(groups.values(), key=lambda group: -len(group["rows"]))
    known = {}
    if args.url:
        session = sign_in(args.url.rstrip("/"))
        listing = session.get(f"{args.url.rstrip('/')}/api/dogs", timeout=60).json()
        for dog in listing["dogs"]:
            vectors = []
            for thumb in dog["thumbs"]:
                vectors.extend(recognizer.dogs(Image.open(io.BytesIO(requests.get(thumb, timeout=60).content)).convert("RGB"), args.confidence))
            if vectors:
                centre = np.mean(vectors, axis=0)
                known[dog["name"]] = centre / np.linalg.norm(centre)
    no_dog = [row for row in rows if not row["vectors"]]
    with (out / "groups.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["group", "dog", "section", "photos", "match"])
        for number, group in enumerate(ordered, start=1):
            centre = np.mean(group["vectors"], axis=0)
            centre = centre / np.linalg.norm(centre)
            best = max(known.items(), key=lambda item: float(item[1] @ centre), default=None)
            score = float(best[1] @ centre) if best else 0.0
            group["name"] = f"G{number:03d}"
            group["suggestion"] = f"looks like {best[0]} ({score:.2f})" if best and score >= args.match else ""
            writer.writerow([group["name"], best[0] if best and score >= args.match else "", "", len(group["rows"]), f"{best[0]} {score:.2f}" if best else ""])
    with (out / "photos.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["group", "file", "sha256"])
        for group in ordered:
            for row in group["rows"].values():
                writer.writerow([group["name"], row["file"], row["sha256"]])
        for row in no_dog:
            writer.writerow(["NO-DOG", row["file"], row["sha256"]])
    sections = []
    for group in ordered + [{"name": "NO-DOG", "rows": {row["sha256"]: row for row in no_dog}}]:
        if not group["rows"]:
            continue
        images = "".join(f'<img src="thumbs/{digest}.jpg" title="{html.escape(Path(row["file"]).name)}" loading="lazy">' for digest, row in group["rows"].items())
        sections.append(f'<section><h2>{group["name"]} <small>{len(group["rows"])} photos {html.escape(group.get("suggestion", ""))}</small></h2><div>{images}</div></section>')
    (out / "review.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>Happy Tails groups</title><style>body{font-family:system-ui;margin:20px}section{margin:0 0 28px}h2 small{color:#777;font-weight:400}div{display:flex;flex-wrap:wrap;gap:6px}img{height:120px;border-radius:6px}</style>"
        + "<h1>Happy Tails photo groups</h1><p>Write each group's dog name in groups.csv. Leave it empty or write skip to leave a group out.</p>"
        + "".join(sections),
        encoding="utf-8",
    )
    print(f"{len(ordered)} groups from {len(rows)} photos, {len(no_dog)} with no dog found.")
    print(f"Open {out / 'review.html'} and fill in {out / 'groups.csv'}.")


def upload(args):
    out = Path(args.out)
    url = args.url.rstrip("/")
    names = {}
    with (out / "groups.csv").open(encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            dog = row["dog"].strip()
            if dog and dog.lower() != "skip":
                names[row["group"]] = (dog, row["section"].strip())
    if not names:
        sys.exit("No group has a dog name in groups.csv yet.")
    with (out / "photos.csv").open(encoding="utf-8-sig") as handle:
        photos = [row for row in csv.DictReader(handle) if row["group"] in names]
    log_path = out / "uploaded.json"
    uploaded = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {}
    session = sign_in(url)
    listing = session.get(f"{url}/api/dogs", timeout=60).json()
    dogs = {dog["name"].lower(): dog["id"] for dog in listing["dogs"]}
    sections = {section.lower(): section for section in listing["sections"]}
    print(f"{len(photos)} photos for {len(set(names.values()))} dogs")
    for number, photo in enumerate(photos, start=1):
        name, section = names[photo["group"]]
        if name.lower() not in dogs:
            response = session.post(f"{url}/dogs", data={"name": name, "section": sections.get(section.lower(), "")}, allow_redirects=False, timeout=60)
            dogs[name.lower()] = int(response.headers["location"].rstrip("/").split("/")[-1])
            print(f"Added {name}")
        dog_id = dogs[name.lower()]
        key = f"{dog_id}:{photo['sha256']}"
        if key in uploaded:
            continue
        path = Path(photo["file"])
        response = session.post(f"{url}/dogs/{dog_id}/photos", files={"files": (path.name, path.read_bytes(), "image/jpeg")}, headers={"accept": "application/json"}, timeout=300)
        if response.status_code != 200:
            print(f"[{number}/{len(photos)}] {path.name} failed ({response.status_code})")
            continue
        uploaded[key] = path.name
        log_path.write_text(json.dumps(uploaded), encoding="utf-8")
        print(f"[{number}/{len(photos)}] {path.name} -> {name}")
    print("Done.")


parser = argparse.ArgumentParser(description="Group Happy Tails photos by dog and upload them.")
commands = parser.add_subparsers(dest="command", required=True)
scan_parser = commands.add_parser("scan", help="Find the dogs in a folder of photos and group them")
scan_parser.add_argument("photos", help="Folder with the photos, for example E:\\DCIM")
scan_parser.add_argument("--out", default="happy-tails-scan", help="Folder for the results")
scan_parser.add_argument("--url", help="Happy Tails address, to suggest names from the dogs already there")
scan_parser.add_argument("--threshold", type=float, default=0.35, help="Higher joins more photos into one group, lower splits them more")
scan_parser.add_argument("--confidence", type=float, default=0.35, help="How sure the dog detector must be")
scan_parser.add_argument("--match", type=float, default=0.75, help="How similar a group must be to an existing dog to suggest its name")
scan_parser.set_defaults(run=scan)
upload_parser = commands.add_parser("upload", help="Upload the named groups to Happy Tails")
upload_parser.add_argument("url", help="Happy Tails address")
upload_parser.add_argument("--out", default="happy-tails-scan", help="Folder with the scan results")
upload_parser.set_defaults(run=upload)
arguments = parser.parse_args()
arguments.run(arguments)
