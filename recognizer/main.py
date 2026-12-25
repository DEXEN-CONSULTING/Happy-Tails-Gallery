import base64
import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from zoneinfo import ZoneInfo

import anthropic
import boto3
import cv2
import numpy as np
import torch
from botocore.config import Config
from fastapi import FastAPI
from PIL import Image, ImageDraw, ImageFilter
from sqlalchemy import create_engine, text
import json

from transformers import AutoImageProcessor, AutoModel, CLIPModel, CLIPProcessor
from ultralytics import YOLO

DATABASE_URL = os.getenv("DATABASE_URL", "").replace("postgres://", "postgresql+psycopg://", 1).replace("postgresql://", "postgresql+psycopg://", 1)
MATCH = float(os.getenv("MATCH_THRESHOLD", "0.72"))
MARGIN = float(os.getenv("MATCH_MARGIN", "0.03"))
GROUP = float(os.getenv("GROUP_THRESHOLD", "0.75"))
CONFIDENCE = float(os.getenv("DOG_CONFIDENCE", "0.35"))
SECOND_CONFIDENCE = float(os.getenv("SECOND_LOOK_CONFIDENCE", "0.2"))
GROUP_MAX = float(os.getenv("GROUP_MAX", "0.8"))
MANY_DOGS = int(os.getenv("MANY_DOGS", "2"))
CLIP_NAME = os.getenv("CLIP_MODEL", "openai/clip-vit-base-patch32")
CLIP_BATCH = int(os.getenv("CLIP_BATCH", "200"))
CLIP_PROMPTS = {
    "sharp": ("a sharp, in focus photo of a dog", "a blurry, out of focus photo"),
    "eyes": ("a dog looking at the camera with its eyes visible", "a dog looking away from the camera"),
    "happy": ("a happy dog with its mouth open", "a sad or bored dog"),
    "playing": ("a dog running or playing", "a dog lying still"),
    "light": ("a bright, well lit photo", "a dark, underexposed photo"),
    "framing": ("a close photo of a dog filling the frame", "a dog small in the distance"),
}
CLIP_WEIGHTS = {"sharp": 0.25, "eyes": 0.2, "happy": 0.2, "playing": 0.05, "light": 0.15, "framing": 0.15}
CALIBRATE_MIN = int(os.getenv("CALIBRATE_MIN", "30"))
SWIPE_BAND = float(os.getenv("SWIPE_BAND", "0.12"))
BOX_BATCH = int(os.getenv("BOX_BATCH", "150"))
MAX_WRONG = float(os.getenv("MAX_WRONG_RATE", "0.01"))
PERSON_CONFIDENCE = float(os.getenv("PERSON_CONFIDENCE", "0.35"))
PEOPLE_BATCH = int(os.getenv("PEOPLE_BATCH", "300"))
FACE_MATCH = float(os.getenv("FACE_MATCH", "0.37"))
FACE_EXAMPLE = float(os.getenv("FACE_EXAMPLE", "0.5"))
FACE_EXAMPLES_MAX = int(os.getenv("FACE_EXAMPLES_MAX", "10"))
BODY_MATCH = float(os.getenv("BODY_MATCH", "0.75"))
BODY_MARGIN = float(os.getenv("BODY_MARGIN", "0.05"))
PEOPLE_MODES = ("none", "gray", "blur", "tight")
PEOPLE_MODE = os.getenv("PEOPLE_MODE", "none")
FACE_SCORE = float(os.getenv("FACE_SCORE", "0.8"))
BLUR_MAX = float(os.getenv("BLUR_MAX", "20"))
DUPLICATE_MATCH = float(os.getenv("DUPLICATE_MATCH", "0.96"))
DUPLICATE_MINUTES = float(os.getenv("DUPLICATE_MINUTES", "3"))
TIDY_BATCH = int(os.getenv("TIDY_BATCH", "300"))
TIDY_ARCHIVE = os.getenv("TIDY_ARCHIVE", "on") == "on"
SECOND_DOG = float(os.getenv("SECOND_DOG", "0.75"))
EDGE_DOG = float(os.getenv("EDGE_DOG", "0.08"))
TINY_DOG = float(os.getenv("TINY_DOG", "0.012"))
SMALL_DOG = float(os.getenv("SMALL_DOG", "0.1"))
MAIN_DOG_FOCUS = float(os.getenv("MAIN_DOG_FOCUS", "0.35"))
LOOKALIKE_GAP = float(os.getenv("LOOKALIKE_GAP", "0.12"))
LOOKALIKE_SIM = float(os.getenv("LOOKALIKE_SIM", "0.9"))
TIE_GAP = float(os.getenv("TIE_GAP", "0.05"))
REFERENCE_MIN = int(os.getenv("REFERENCE_MIN", "4"))
REFERENCE_MAX = int(os.getenv("REFERENCE_MAX", "10"))
REFERENCE_WEIGHT = float(os.getenv("REFERENCE_WEIGHT", "0.7"))
BACKGROUND_BATCH = int(os.getenv("BACKGROUND_BATCH", "200"))
SHARPNESS_VERSION = 2
QUALITY_GATE = os.getenv("QUALITY_GATE", "measure")
STAY_FILTER = os.getenv("STAY_FILTER", "on") == "on"
STAY_MARGIN_DAYS = int(os.getenv("STAY_MARGIN_DAYS", "1"))
CAMERA_TRUST_DAYS = float(os.getenv("CAMERA_TRUST_DAYS", "14"))
BATCH_SPREAD_HOURS = float(os.getenv("BATCH_SPREAD_HOURS", "48"))
TIME_ZONE = os.getenv("TIME_ZONE", "America/Toronto")
LOCAL_TZ = ZoneInfo(TIME_ZONE)
QUALITY_BATCH = int(os.getenv("QUALITY_BATCH", "200"))
QUALITY_FOCUS = float(os.getenv("QUALITY_FOCUS", "40"))
QUALITY_SHARE = float(os.getenv("QUALITY_SHARE", "0.3"))
QUALITY_AREA = float(os.getenv("QUALITY_AREA", "0.02"))
QUALITY_VERSION = 1
AUTO_FIX = os.getenv("AUTO_FIX", "measure")
FIX_BATCH = int(os.getenv("FIX_BATCH", "300"))
FIX_VERSION = 3
FIX_LIMIT = int(os.getenv("FIX_LIMIT", "0"))
TAG_MODEL = os.getenv("TAG_MODEL", "claude-haiku-5-5")
TAG_BATCH = int(os.getenv("TAG_BATCH", "200"))
TAG_WORKERS = int(os.getenv("TAG_WORKERS", "4"))
TAG_DAILY_MAX = int(os.getenv("TAG_DAILY_MAX", "4000"))
TAG_SIZE = int(os.getenv("TAG_SIZE", "1024"))
TAG_PROMPT = """This photo is from a dog boarding place and may be used in its social media posts. The main dog is the largest one in focus. Describe the photo:
- scene: what the ground and surroundings of the main dog mostly are. snow if there is snow on the ground, even in part.
- houses: true if a doghouse, cabin, house, shed or any other building shows, even blurred in the background.
- people: true if a person or any part of one shows, like legs, a hand or a sleeve.
- dogs: how many dogs show, blurred ones included.
- expression: happy if the main dog's mouth is open and relaxed or it looks playful; calm if it looks relaxed with its mouth closed; serious if it looks tense, sad, scared, angry or bored; hidden if its face can't be seen well, like from behind.
- cut_off: true if the edge of the photo cuts the main dog's head, ears or muzzle, or cuts its body in an awkward place. A close portrait with the whole head and the chest is not cut off.
- face: the box around the main dog's whole head, ears included. All zeros if expression is hidden.
- body: the box around all of the main dog that shows.
Boxes are in pixels of this photo, which is {width} wide and {height} high, from its top left corner."""
TAG_BOX = {"type": "object", "properties": {side: {"type": "integer"} for side in ("left", "top", "right", "bottom")}, "required": ["left", "top", "right", "bottom"], "additionalProperties": False}
TAG_FIELDS = {
    "scene": {"type": "string", "enum": ["snow", "grass", "forest", "water", "ground", "indoor", "other"]},
    "houses": {"type": "boolean"},
    "people": {"type": "boolean"},
    "dogs": {"type": "integer"},
    "expression": {"type": "string", "enum": ["happy", "calm", "serious", "hidden"]},
    "cut_off": {"type": "boolean"},
    "face": TAG_BOX,
    "body": TAG_BOX,
}
TAG_SCHEMA = {"type": "object", "properties": TAG_FIELDS, "required": list(TAG_FIELDS), "additionalProperties": False}
CACHE_CONTROL = "public, max-age=31536000, immutable"
quality_reported = False
fix_reported = False
diagnosed = False
events_ready = False
lookalikes_logged = False
DOG_CLASS = 16
PERSON_CLASS = 0
NEUTRAL = (124, 116, 104)

torch.set_num_threads(int(os.getenv("THREADS", "2")))
detector = YOLO("yolov8n.pt")
second_detector = YOLO("yolov8m.pt")
segmenter = YOLO("yolov8n-seg.pt")
try:
    face_finder = cv2.FaceDetectorYN.create("/srv/yunet.onnx", "", (320, 320), FACE_SCORE, 0.3, 5000)
    face_reader = cv2.FaceRecognizerSF.create("/srv/sface.onnx", "")
except cv2.error as error:
    print(f"face models not loaded {error}", flush=True)
    face_finder = face_reader = None
processor = AutoImageProcessor.from_pretrained("facebook/dinov2-small")
model = AutoModel.from_pretrained("facebook/dinov2-small").eval()
clip_processor = CLIPProcessor.from_pretrained(CLIP_NAME)
clip_model = CLIPModel.from_pretrained(CLIP_NAME).eval()
with torch.no_grad():
    prompt_output = clip_model.get_text_features(**clip_processor(text=[prompt for pair in CLIP_PROMPTS.values() for prompt in pair], padding=True, return_tensors="pt"))
prompt_matrix = getattr(prompt_output, "pooler_output", prompt_output).numpy()
prompt_matrix = prompt_matrix / np.linalg.norm(prompt_matrix, axis=1, keepdims=True)
bucket = os.getenv("S3_BUCKET", "")
s3 = boto3.client(
    "s3",
    endpoint_url=os.getenv("S3_ENDPOINT") or None,
    region_name=os.getenv("S3_REGION", "auto"),
    aws_access_key_id=os.getenv("S3_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY"),
    config=Config(signature_version="s3v4", s3={"addressing_style": os.getenv("S3_URL_STYLE", "virtual")}),
)
lock = threading.Lock()
app = FastAPI(title="Happy Tails recognizer")


def boxes_in(key: str):
    image = Image.open(io.BytesIO(s3.get_object(Bucket=bucket, Key=key)["Body"].read())).convert("RGB")
    result = detector.predict(image, classes=[DOG_CLASS], conf=CONFIDENCE, verbose=False)[0]
    if not len(result.boxes):
        result = second_detector.predict(image, classes=[DOG_CLASS], conf=SECOND_CONFIDENCE, verbose=False)[0]
    return image, sorted(result.boxes.xyxy.tolist(), key=lambda box: -(box[2] - box[0]) * (box[3] - box[1]))


def people_in(image):
    result = segmenter.predict(image, classes=[PERSON_CLASS, DOG_CLASS], conf=PERSON_CONFIDENCE, verbose=False)[0]
    masks = {PERSON_CLASS: Image.new("L", image.size, 0), DOG_CLASS: Image.new("L", image.size, 0)}
    kinds = [int(kind) for kind in result.boxes.cls.tolist()]
    for kind, polygon in zip(kinds, result.masks.xy if result.masks is not None else []):
        if len(polygon) >= 3:
            ImageDraw.Draw(masks[kind]).polygon([tuple(point) for point in polygon.tolist()], fill=255)
    dogs = np.asarray(masks[DOG_CLASS]) > 0
    return kinds.count(PERSON_CLASS), (np.asarray(masks[PERSON_CLASS]) > 0) & ~dogs, dogs


def embed(image, boxes, erase, mode=PEOPLE_MODE):
    if erase.any() and mode in ("gray", "blur"):
        pixels = np.asarray(image).copy()
        pixels[erase] = NEUTRAL if mode == "gray" else np.asarray(image.filter(ImageFilter.GaussianBlur(24)))[erase]
        image = Image.fromarray(pixels)
    crops = []
    for left, top, right, bottom in boxes:
        margin_x, margin_y = ((right - left) * 0.08, (bottom - top) * 0.08) if not (mode == "tight" and erase.any()) else (0, 0)
        crops.append(image.crop((max(0, left - margin_x), max(0, top - margin_y), min(image.width, right + margin_x), min(image.height, bottom + margin_y))))
    if not crops:
        return []
    with torch.no_grad():
        vectors = model(**processor(images=crops, return_tensors="pt")).last_hidden_state[:, 0].numpy()
    return list(vectors / np.linalg.norm(vectors, axis=1, keepdims=True))


def dogs_in(key: str):
    image, boxes = boxes_in(key)
    people, erase, dogs = people_in(image)
    kept = []
    for box in boxes:
        left, top, right, bottom = (int(round(value)) for value in box)
        area = erase[top:bottom, left:right]
        if not (area.size and area.mean() > 0.7 and dogs[top:bottom, left:right].mean() < 0.15):
            kept.append(box)
    return embed(image, kept, erase), [[left / image.width, top / image.height, right / image.width, bottom / image.height] for left, top, right, bottom in kept], people


def top_dog(vector, ids, dogs, matrix, skip):
    scores = matrix @ vector
    scores[ids == skip] = -2.0
    best = {}
    for dog_id, score in zip(dogs.tolist(), scores.tolist()):
        best[dog_id] = max(best.get(dog_id, -2.0), score)
    return max(best, key=best.get, default=None)


def confirmed_refs(connection):
    rows = connection.execute(text("select id, dog_id, vector from faces where dog_id is not null and confirmed")).all()
    if not rows:
        return np.array([]), np.array([]), np.zeros((0, 384), dtype=np.float32)
    return np.array([row.id for row in rows]), np.array([row.dog_id for row in rows]), np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])


def clean_people(engine):
    with engine.begin() as connection:
        images = connection.execute(text("select * from (select 'upload_id' as owner, id, web_key from uploads where people is null and status <> 'pending' union all select 'photo_id', id, web_key from dog_photos where people is null and indexed and upload_id is null) as images order by id desc limit :limit"), {"limit": PEOPLE_BATCH}).all()
        before = confirmed_refs(connection)
    changed = []
    with_people = 0
    for item in images:
        try:
            image = Image.open(io.BytesIO(s3.get_object(Bucket=bucket, Key=item.web_key)["Body"].read())).convert("RGB")
            people, erase, _ = people_in(image)
        except Exception as error:
            print(f"people check failed {item.owner}={item.id} {error}", flush=True)
            people, erase = 0, None
        with engine.begin() as connection:
            if people:
                with_people += 1
                faces = connection.execute(text(f"select id, dog_id, confirmed, box, vector from faces where {item.owner} = :id and cardinality(box) = 4 order by id"), {"id": item.id}).all()
                vectors = embed(image, [[face.box[0] * image.width, face.box[1] * image.height, face.box[2] * image.width, face.box[3] * image.height] for face in faces], erase)
                for face, vector in zip(faces, vectors):
                    connection.execute(text("update faces set vector = :vector where id = :id"), {"vector": vector.astype(np.float32).tobytes(), "id": face.id})
                    if face.confirmed and face.dog_id is not None:
                        changed.append((face.id, face.dog_id, np.frombuffer(face.vector, dtype=np.float32), vector))
            table = "uploads" if item.owner == "upload_id" else "dog_photos"
            connection.execute(text(f"update {table} set people = :people where id = :id"), {"people": people, "id": item.id})
    if not images:
        return False
    with engine.begin() as connection:
        after = confirmed_refs(connection)
    right_before = sum(top_dog(old, *before, face_id) == dog_id for face_id, dog_id, old, _ in changed)
    right_after = sum(top_dog(new, *after, face_id) == dog_id for face_id, dog_id, _, new in changed)
    print(f"people checked images={len(images)} with_people={with_people} confirmed_faces={len(changed)} right_before={right_before} right_after={right_after}", flush=True)
    return len(images) == PEOPLE_BATCH


def load(key: str):
    return Image.open(io.BytesIO(s3.get_object(Bucket=bucket, Key=key)["Body"].read())).convert("RGB")


def faces_in(image):
    pixels = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    face_finder.setInputSize((pixels.shape[1], pixels.shape[0]))
    _, found = face_finder.detect(pixels)
    vectors = []
    for face in found if found is not None else []:
        vector = face_reader.feature(face_reader.alignCrop(pixels, face)).flatten()
        vectors.append((float(face[2] * face[3]), vector / np.linalg.norm(vector)))
    return vectors


def sharpness_of(image, boxes):
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    regions = [gray[int(top * height):int(bottom * height), int(left * width):int(right * width)] for left, top, right, bottom in boxes if (right - left) * (bottom - top) > 0.01] or [gray]
    scores = []
    for region in regions:
        low, high = np.percentile(region, (1, 99))
        region = np.clip((region.astype(np.float32) - low) * (255.0 / max(high - low, 1.0)), 0, 255).astype(np.uint8)
        scale = min(1.0, 512 / max(region.shape))
        resized = cv2.resize(region, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else region
        scores.append(float(cv2.Laplacian(resized, cv2.CV_64F).var()))
    return max(scores)


def note(connection, upload_id, event, detail):
    if events_ready:
        connection.execute(text("insert into upload_events (batch, upload_id, filename, event, detail, person, created_at) select coalesce((select batch from upload_events where upload_id = :id and batch <> '' order by id limit 1), ''), :id, coalesce((select filename from uploads where id = :id), ''), :event, :detail, 'recognizer', now()"), {"id": upload_id, "event": event, "detail": detail})
    print(f"photo upload={upload_id} event={event} {detail}", flush=True)


def tidy(engine):
    with engine.begin() as connection:
        version = connection.execute(text("select value from recognizer_settings where name = 'sharpness_version'")).scalar()
        if version != SHARPNESS_VERSION:
            connection.execute(text("update uploads set sharpness = null where tidied_at is null"))
            connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('sharpness_version', :value, now()) on conflict (name) do update set value = excluded.value, updated_at = now()"), {"value": SHARPNESS_VERSION})
        rows = connection.execute(text("select u.id, u.web_key, u.look is not null as has_look, coalesce(array_agg(f.box) filter (where cardinality(f.box) = 4), '{}') as boxes from uploads u left join faces f on f.upload_id = u.id where u.sharpness is null and u.status <> 'pending' group by u.id order by u.id desc limit :limit"), {"limit": TIDY_BATCH}).all()
    for row in rows:
        look = None
        try:
            image = load(row.web_key)
            sharpness = sharpness_of(image, row.boxes)
            if not row.has_look:
                with torch.no_grad():
                    look = model(**processor(images=[image], return_tensors="pt")).last_hidden_state[0, 0].numpy()
                look = (look / np.linalg.norm(look)).astype(np.float32).tobytes()
        except Exception as error:
            sharpness = -1.0
            with engine.begin() as connection:
                note(connection, row.id, "error", f"could not check sharpness or look: {error}")
        with engine.begin() as connection:
            connection.execute(text("update uploads set sharpness = :sharpness, look = coalesce(:look, look) where id = :id"), {"sharpness": sharpness, "look": look, "id": row.id})
    with engine.begin() as connection:
        moved = connection.execute(text("update uploads set status = 'kept' where status = 'no_dog' and archived_at is null and people > 0 returning id")).scalars().all()
        for upload_id in moved:
            note(connection, upload_id, "other_photos", "people but no dog, moved to Other photos")
        kept = len(moved)
        if kept:
            print(f"moved photos with people and no dog to Other photos count={kept}", flush=True)
        if TIDY_ARCHIVE:
            emptied = connection.execute(text("update uploads set archived_at = now(), archive_reason = 'no_dog' where status = 'no_dog' and archived_at is null and archive_reason = '' and people = 0 and not liked and not public and id not in (select upload_id from album_items where upload_id is not null) returning id")).scalars().all()
            for upload_id in emptied:
                note(connection, upload_id, "archived", "no dog or person found, archived")
            empty = len(emptied)
            if empty:
                print(f"archived photos with no dog or person count={empty}", flush=True)
        batch = connection.execute(text("select id, sharpness, look, coalesce(camera_taken_at, created_at) as moment from uploads where sharpness >= 0 and tidied_at is null and archived_at is null and archive_reason = '' order by id limit :limit"), {"limit": TIDY_BATCH}).all()
        if not batch:
            return bool(rows)
        protected = set(connection.execute(text("select upload_id from album_items where upload_id is not null union select p.upload_id from dog_photos p join dogs d on d.cover_photo_id = p.id where p.upload_id is not null union select id from uploads where archive_reason <> '' or liked or public")).scalars())
        blurry = [row.id for row in batch if row.sharpness < BLUR_MAX and row.id not in protected]
        duplicates = {}
        for row in batch:
            if row.look is None or row.id in blurry or row.id in duplicates:
                continue
            near = connection.execute(text("select id, sharpness, look from uploads where id <> :id and look is not null and archived_at is null and sharpness >= :blur and coalesce(camera_taken_at, created_at) between :start and :end"), {"id": row.id, "blur": BLUR_MAX, "start": row.moment - timedelta(minutes=DUPLICATE_MINUTES), "end": row.moment + timedelta(minutes=DUPLICATE_MINUTES)}).all()
            vector = np.frombuffer(row.look, dtype=np.float32)
            group = [other for other in near if float(np.frombuffer(other.look, dtype=np.float32) @ vector) >= DUPLICATE_MATCH and other.id not in duplicates]
            if not group:
                continue
            best = max([row, *group], key=lambda item: item.sharpness)
            for item in [row, *group]:
                if item.id != best.id and item.id not in protected:
                    duplicates[item.id] = (best.id, float(np.frombuffer(item.look, dtype=np.float32) @ np.frombuffer(best.look, dtype=np.float32)), item.sharpness, best.sharpness)
        sharp = sorted(row.sharpness for row in batch)
        print(f"tidy checked={len(batch)} blurry={len(blurry)} duplicates={len(duplicates)} sharpness_p10={sharp[len(sharp) // 10]:.0f} p50={sharp[len(sharp) // 2]:.0f} p90={sharp[len(sharp) * 9 // 10]:.0f} archive={'on' if TIDY_ARCHIVE else 'off'}", flush=True)
        if not TIDY_ARCHIVE:
            return bool(rows)
        sharpness = {row.id: row.sharpness for row in batch}
        for upload_id in blurry:
            connection.execute(text("update uploads set archived_at = now(), archive_reason = 'blurry' where id = :id"), {"id": upload_id})
            note(connection, upload_id, "blurry", f"sharpness {sharpness[upload_id]:.0f}, under the limit of {BLUR_MAX:.0f}; archived, can be restored")
        for upload_id, (keep_id, similarity, mine, theirs) in duplicates.items():
            connection.execute(text("update uploads set archived_at = now(), archive_reason = 'duplicate', keep_id = :keep where id = :id"), {"id": upload_id, "keep": keep_id})
            note(connection, upload_id, "look_alike", f"{similarity:.0%} alike to photo #{keep_id} taken within {DUPLICATE_MINUTES:.0f} min (limit {DUPLICATE_MATCH:.0%}); kept #{keep_id}, sharper ({theirs:.0f} vs {mine:.0f}); archived, can be restored")
        connection.execute(text("update dog_photos set archived_at = now() where archived_at is null and upload_id in (select id from uploads where archived_at is not null)"))
        connection.execute(text("update uploads set tidied_at = now() where id = any(:ids)"), {"ids": [row.id for row in batch]})
    return bool(rows) or len(batch) == TIDY_BATCH


def upload_step(connection, upload_id):
    upload = connection.execute(text("select status, archived_at, archive_reason, liked, public from uploads where id = :id"), {"id": upload_id}).mappings().first()
    saved = connection.execute(text("select id, dog_id, predicted_dog_id, group_key, confirmed, review, checked_at, candidates, not_dogs, excluded, reference, pinned, skip_reference from faces where upload_id = :id"), {"id": upload_id}).mappings().all()
    return json.loads(json.dumps({"upload": upload_id, **upload, "faces": {str(row["id"]): {name: value for name, value in row.items() if name != "id"} for row in saved}, "dogs": sorted(connection.execute(text("select distinct dog_id from dog_photos where upload_id = :id"), {"id": upload_id}).scalars().all())}, default=str))


def focus_of(region):
    low, high = np.percentile(region, (1, 99))
    region = np.clip((region.astype(np.float32) - low) * (255.0 / max(high - low, 1.0)), 0, 255).astype(np.uint8)
    scale = min(1.0, 256 / max(region.shape))
    region = cv2.resize(region, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else region
    return float(cv2.Laplacian(region, cv2.CV_64F).var())


def stretched(gray):
    low, high = np.percentile(gray, (1, 99))
    gain = min(4.0, 255.0 / max(high - low, 1.0))
    return cv2.GaussianBlur(np.clip((gray.astype(np.float32) - np.float32(low)) * np.float32(gain), 0, 255).astype(np.float32), (3, 3), 0.8)


def focus_grid(gray, grid):
    height, width = gray.shape
    edges = cv2.Laplacian(gray, cv2.CV_32F)
    tiles = [edges[row * height // grid:(row + 1) * height // grid, column * width // grid:(column + 1) * width // grid] for row in range(grid) for column in range(grid)]
    return max((float(tile.var()) for tile in tiles if tile.size >= 64), default=0.0)


def photo_quality(engine):
    global quality_reported
    with engine.begin() as connection:
        if connection.execute(text("select value from recognizer_settings where name = 'quality_version'")).scalar() != QUALITY_VERSION:
            connection.execute(text("update dog_photos set quality_checked_at = null"))
            connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('quality_version', :value, now()) on conflict (name) do update set value = excluded.value, updated_at = now()"), {"value": QUALITY_VERSION})
        rows = connection.execute(text("select p.upload_id, u.web_key, array_agg(p.id order by p.id) as photos, array_agg(p.dog_id order by p.id) as dogs from dog_photos p join uploads u on u.id = p.upload_id where p.quality_checked_at is null and p.archived_at is null and u.archived_at is null group by p.upload_id, u.web_key order by p.upload_id desc limit :limit"), {"limit": QUALITY_BATCH}).all()
    for row in rows:
        with engine.begin() as connection:
            boxes = {}
            for face in connection.execute(text("select dog_id, box from faces where upload_id = :id and dog_id = any(:dogs) and cardinality(box) = 4"), {"id": row.upload_id, "dogs": row.dogs}):
                left, top, right, bottom = face.box
                if face.dog_id not in boxes or (right - left) * (bottom - top) > boxes[face.dog_id][0]:
                    boxes[face.dog_id] = ((right - left) * (bottom - top), face.box)
        try:
            image = load(row.web_key)
            scale = 1024 / max(image.size)
            gray = cv2.cvtColor(np.asarray(image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS)), cv2.COLOR_RGB2GRAY)
            frame = stretched(gray)
            frame_focus = focus_grid(frame, 6) or 1.0
            height, width = frame.shape
            values = []
            for photo_id, dog_id in zip(row.photos, row.dogs):
                area, box = boxes.get(dog_id, (None, None))
                if box is None:
                    values.append({"id": photo_id, "focus": frame_focus, "share": 1.0, "area": None})
                    continue
                left, top, right, bottom = box
                crop = frame[max(int(top * height), 0):max(int(bottom * height), 1), max(int(left * width), 0):max(int(right * width), 1)]
                focus = focus_grid(crop, 3 if min(crop.shape) >= 96 else 1) if crop.size >= 64 else 0.0
                values.append({"id": photo_id, "focus": focus, "share": focus / frame_focus, "area": float(area)})
        except Exception as error:
            print(f"quality check failed upload={row.upload_id} {error}", flush=True)
            values = [{"id": photo_id, "focus": None, "share": None, "area": None} for photo_id in row.photos]
        with engine.begin() as connection:
            for value in values:
                connection.execute(text("update dog_photos set dog_focus = :focus, dog_share = :share, dog_area = :area, quality_checked_at = now() where id = :id"), value)
    with engine.begin() as connection:
        reason = "case when p.dog_focus < :focus then 'soft' when p.dog_area is not null and p.dog_area < :area then 'small' when p.dog_share < :share then 'background' else '' end"
        protected = "(p.liked or p.public or p.quality_reason = 'liked' or exists (select 1 from album_items a where a.photo_id = p.id or (p.upload_id is not null and a.upload_id = p.upload_id)) or exists (select 1 from dogs d where d.cover_photo_id = p.id) or exists (select 1 from photo_likes l where l.photo_id = p.id or (p.upload_id is not null and l.upload_id = p.upload_id)) or exists (select 1 from faces f where f.upload_id = p.upload_id and f.dog_id = p.dog_id and (f.reference or f.pinned)))"
        limits = {"focus": QUALITY_FOCUS, "area": QUALITY_AREA, "share": QUALITY_SHARE}
        if QUALITY_GATE == "on":
            hidden = connection.execute(text(f"update dog_photos p set quality_hidden_at = now(), quality_reason = {reason} where p.quality_hidden_at is null and p.archived_at is null and p.dog_focus is not null and {reason} <> '' and not {protected} returning p.id, p.quality_reason"), limits).all()
            shown = connection.execute(text(f"update dog_photos p set quality_hidden_at = null, quality_reason = '' where p.quality_hidden_at is not null and ({reason} = '' or {protected}) returning p.id"), limits).all()
        else:
            hidden = []
            shown = connection.execute(text("update dog_photos p set quality_hidden_at = null, quality_reason = '' where p.quality_hidden_at is not null returning p.id")).all()
        if rows:
            print(f"quality checked uploads={len(rows)} left={connection.execute(text('select count(distinct p.upload_id) from dog_photos p join uploads u on u.id = p.upload_id where p.quality_checked_at is null and p.archived_at is null and u.archived_at is null')).scalar()}", flush=True)
        if hidden or shown:
            counts = {}
            for item in hidden:
                counts[item.quality_reason] = counts.get(item.quality_reason, 0) + 1
            print(f"dog galleries quality gate={QUALITY_GATE} hidden={len(hidden)} {' '.join(f'{name}={count}' for name, count in sorted(counts.items()))} shown_again={len(shown)} limits focus={QUALITY_FOCUS} area={QUALITY_AREA} share={QUALITY_SHARE}", flush=True)
        if len(rows) < QUALITY_BATCH and not quality_reported:
            quality_reported = True
            stats = connection.execute(text(f"select count(*) as photos, percentile_cont(array[0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9]) within group (order by dog_focus) as focus, percentile_cont(array[0.05, 0.1, 0.2, 0.3, 0.5]) within group (order by dog_share) as share, percentile_cont(array[0.05, 0.1, 0.2, 0.3, 0.5]) within group (order by dog_area) as area, count(*) filter (where {reason} = 'soft') as soft, count(*) filter (where {reason} = 'small') as small, count(*) filter (where {reason} = 'background') as background, count(*) filter (where {reason} <> '' and {protected}) as protected_below from dog_photos p where p.archived_at is null and p.dog_focus is not null"), limits).one()
            print(f"quality report photos={stats.photos} focus_p5_10_20_30_50_70_90={[round(value) for value in stats.focus or []]} share_p5_10_20_30_50={[round(value, 2) for value in stats.share or []]} area_p5_10_20_30_50={[round(value, 3) for value in stats.area or []]} below_limits soft={stats.soft} small={stats.small} background={stats.background} protected={stats.protected_below}", flush=True)
            for name, column, bands in (("focus", "dog_focus", ((0, 0.05), (0.05, 0.1), (0.1, 0.2), (0.2, 0.3), (0.3, 0.4))), ("share", "dog_share", ((0, 0.05), (0.05, 0.1), (0.1, 0.2))), ("area", "dog_area", ((0, 0.05), (0.05, 0.1)))):
                for low, high in bands:
                    refs = connection.execute(text(f"with ranked as (select id, {column} as value, percent_rank() over (order by {column}) as rank from dog_photos where archived_at is null and {column} is not null) select id, value from ranked where rank >= :low and rank < :high order by random() limit 18"), {"low": low, "high": high}).all()
                    print(f"quality sample {name} band={low:.2f}-{high:.2f} refs={','.join(f'p{ref.id}:{ref.value:.3g}' for ref in refs)}", flush=True)
    return len(rows) == QUALITY_BATCH


def tone_stats(rgb):
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    light, red, yellow = lab[..., 0] * (100 / 255), lab[..., 1] - 128, lab[..., 2] - 128
    chroma = np.hypot(red, yellow)
    neutral = (chroma < 18) & (light > 15) & (light < 97)
    low, middle, high = np.percentile(light, (1, 50, 99))
    share = float(neutral.mean())
    cast = (float(red[neutral].mean()), float(yellow[neutral].mean())) if share > 0.05 else (0.0, 0.0)
    return {"low": float(low), "middle": float(middle), "high": float(high), "dark": float((light < 12).mean()), "chroma": float(chroma.mean()), "cast": cast, "neutral": share}


def fix_needs(stats):
    needs = []
    if stats["high"] < 25:
        return needs
    if stats["high"] < 78 or stats["middle"] < 28:
        needs.append("exposure")
    if stats["high"] - stats["low"] < 55:
        needs.append("contrast")
    if np.hypot(*stats["cast"]) > 7:
        needs.append("white_balance")
    if stats["dark"] > 0.3 and stats["middle"] < 45:
        needs.append("shadows")
    if needs and 1.5 < stats["chroma"] < 9:
        needs.append("vibrance")
    return needs


def corrected(rgb, needs):
    stats = tone_stats(rgb)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    light, red, yellow = lab[..., 0] * (100 / 255), lab[..., 1] - 128, lab[..., 2] - 128
    if "white_balance" in needs:
        red -= float(np.clip(0.8 * stats["cast"][0], -15, 15))
        yellow -= float(np.clip(0.8 * stats["cast"][1], -15, 15))
    if "exposure" in needs:
        if stats["high"] < 78:
            light = light * min(1.5, 90 / max(stats["high"], 1.0))
        middle = float(np.percentile(light, 50))
        if middle < 30:
            light = 100 * np.power(np.clip(light / 100, 0, 1), float(np.clip(np.log(0.4) / np.log(max(middle, 1.0) / 100), 0.6, 1.0)))
        light = np.where(light > 85, 85 + (light - 85) / (1 + (light - 85) / 15), light)
    if "contrast" in needs:
        low, high = np.percentile(light, (1, 99))
        if high - low > 5:
            light = 0.3 * light + 0.7 * ((light - low) / (high - low) * 94 + 3)
    if "shadows" in needs:
        light = light + 12 * np.square(np.clip(1 - light / 40, 0, 1))
    if "vibrance" in needs:
        boost = 1 + 0.35 * np.clip(1 - np.hypot(red, yellow) / 40, 0, 1)
        red, yellow = red * boost, yellow * boost
    lab = np.dstack([np.clip(light, 0, 100) * (255 / 100), np.clip(red + 128, 0, 255), np.clip(yellow + 128, 0, 255)]).astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)


def jpeg(image, size, quality):
    image = image.copy()
    image.thumbnail((size, size), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality, optimize=True, progressive=True)
    return buffer.getvalue()


def auto_fix(engine):
    global fix_reported
    if AUTO_FIX == "off":
        return False
    with engine.begin() as connection:
        if connection.execute(text("select value from recognizer_settings where name = 'fix_version'")).scalar() != FIX_VERSION:
            plain = connection.execute(text("select id, web_key, plain_web_key, plain_thumb_key from uploads where fix_detail = 'fixed: vibrance' and plain_web_key <> ''")).all()
            for row in plain:
                connection.execute(text("update dog_photos set web_key = :web, thumb_key = :thumb where upload_id = :id and web_key = :fixed"), {"web": row.plain_web_key, "thumb": row.plain_thumb_key, "id": row.id, "fixed": row.web_key})
                connection.execute(text("update uploads set web_key = plain_web_key, thumb_key = plain_thumb_key, fixed_at = null where id = :id"), {"id": row.id})
            if plain:
                print(f"auto fix put back photos that only had color intensity raised count={len(plain)}", flush=True)
            connection.execute(text("update uploads set fix_checked_at = null, fix_detail = '' where fixed_at is null and fix_detail not like 'undone%'"))
            connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('fix_version', :value, now()) on conflict (name) do update set value = excluded.value, updated_at = now()"), {"value": FIX_VERSION})
        rows = connection.execute(text("select id, thumb_key from uploads where fix_checked_at is null and fixed_at is null and archived_at is null and status <> 'pending' order by id desc limit :limit"), {"limit": FIX_BATCH}).all()
    for row in rows:
        try:
            needs = fix_needs(tone_stats(np.asarray(load(row.thumb_key))))
        except Exception as error:
            print(f"fix check failed upload={row.id} {error}", flush=True)
            needs = []
        with engine.begin() as connection:
            connection.execute(text("update uploads set fix_checked_at = now(), fix_detail = :detail where id = :id"), {"detail": f"needs: {', '.join(needs)}" if needs else "", "id": row.id})
    fixed, done = 0, []
    if AUTO_FIX == "on":
        with engine.begin() as connection:
            room = FIX_LIMIT - connection.execute(text("select count(*) from uploads where fixed_at is not null")).scalar() if FIX_LIMIT else FIX_BATCH
            waiting = connection.execute(text("select u.id, u.web_key, u.thumb_key, u.fix_detail, (select min(p.id) from dog_photos p where p.upload_id = u.id) as photo from uploads u where u.fixed_at is null and u.fix_checked_at is not null and u.fix_detail like 'needs: %' and u.archived_at is null order by u.id desc limit :limit"), {"limit": max(0, min(room, FIX_BATCH))}).all()
        for row in waiting:
            needs = row.fix_detail.removeprefix("needs: ").split(", ")
            try:
                image = Image.fromarray(corrected(np.asarray(load(row.web_key)), needs))
                stem = f"fixed/{row.id}-{FIX_VERSION}"
                web_key, thumb_key = f"web/{stem}.jpg", f"thumbs/{stem}.jpg"
                small = jpeg(image, 720, 85)
                s3.put_object(Bucket=bucket, Key=web_key, Body=jpeg(image, 2048, 88), ContentType="image/jpeg", CacheControl=CACHE_CONTROL)
                s3.put_object(Bucket=bucket, Key=thumb_key, Body=small, ContentType="image/jpeg", CacheControl=CACHE_CONTROL)
                s3.put_object(Bucket=bucket, Key=f"minis/{stem}.jpg", Body=jpeg(Image.open(io.BytesIO(small)), 400, 82), ContentType="image/jpeg", CacheControl=CACHE_CONTROL)
            except Exception as error:
                print(f"fix failed upload={row.id} {error}", flush=True)
                with engine.begin() as connection:
                    connection.execute(text("update uploads set fix_detail = :detail where id = :id"), {"detail": f"failed: {error}"[:300], "id": row.id})
                continue
            with engine.begin() as connection:
                connection.execute(text("update dog_photos set web_key = :web, thumb_key = :thumb where upload_id = :id and web_key = :old_web"), {"web": web_key, "thumb": thumb_key, "id": row.id, "old_web": row.web_key})
                connection.execute(text("update uploads set plain_web_key = web_key, plain_thumb_key = thumb_key, web_key = :web, thumb_key = :thumb, fixed_at = now(), fix_detail = :detail where id = :id"), {"web": web_key, "thumb": thumb_key, "detail": "fixed: " + ", ".join(needs), "id": row.id})
                note(connection, row.id, "auto_fixed", f"color and light corrected ({', '.join(needs)}); the original is kept and can be restored")
            fixed += 1
            done.append(f"p{row.photo}" if row.photo else f"u{row.id}")
        if fixed:
            print(f"auto fix corrected photos={fixed} refs={','.join(done)}", flush=True)
    if len(rows) < FIX_BATCH and not fix_reported:
        fix_reported = True
        with engine.begin() as connection:
            total = connection.execute(text("select count(*) from uploads where fix_checked_at is not null and archived_at is null")).scalar()
            report = connection.execute(text("select need, count(*) from uploads, unnest(string_to_array(regexp_replace(fix_detail, '^(needs|fixed): ', ''), ', ')) as need where fix_detail ~ '^(needs|fixed): ' and archived_at is null group by need")).all()
            flagged = connection.execute(text("select count(*) from uploads where fix_detail ~ '^(needs|fixed): ' and archived_at is null")).scalar()
            print(f"auto fix report mode={AUTO_FIX} checked={total} need_fixing={flagged} {' '.join(f'{name}={count}' for name, count in report)}", flush=True)
            for name, _ in report:
                refs = connection.execute(text("select min(p.id) as photo, u.id from uploads u left join dog_photos p on p.upload_id = u.id where u.archived_at is null and u.fix_detail ~ ('^(needs|fixed): .*' || :name) group by u.id order by random() limit 12"), {"name": name}).all()
                print(f"auto fix sample {name} refs={','.join(f'p{ref.photo}' if ref.photo else f'u{ref.id}' for ref in refs)}", flush=True)
    return len(rows) == FIX_BATCH or fixed == FIX_BATCH


def background_faces(engine):
    with engine.begin() as connection:
        connection.execute(text("create table if not exists face_backgrounds (face_id integer primary key, area real, sharpness real, background boolean not null default false, checked_at timestamptz not null default now())"))
        if not connection.execute(text("select 1 from recognizer_settings where name = 'background_start'")).first():
            connection.execute(text("insert into face_backgrounds (face_id) select id from faces where dog_id is not null or confirmed or review on conflict do nothing"))
            connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('background_start', 1, now())"))
        if not connection.execute(text("select 1 from recognizer_settings where name = 'background_v2'")).first():
            again = connection.execute(text("update face_backgrounds b set area = null from faces f where f.id = b.face_id and not b.background and not f.confirmed and not f.review")).rowcount
            connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('background_v2', 1, now())"))
            print(f"main dog check queued again faces={again}", flush=True)
        if not connection.execute(text("select 1 from recognizer_settings where name = 'background_v3'")).first():
            again = connection.execute(text("update face_backgrounds b set area = null from faces f where f.id = b.face_id and not b.background and not f.confirmed and not f.review and f.dog_id is null")).rowcount
            connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('background_v3', 1, now())"))
            print(f"main dog check with focus queued again faces={again}", flush=True)
        uploads = connection.execute(text("select u.id, u.web_key from uploads u where u.archived_at is null and u.status = 'done' and exists (select 1 from faces f where f.upload_id = u.id and cardinality(f.box) = 4 and not f.confirmed and not f.review and f.id not in (select face_id from face_backgrounds where area is not null)) order by u.id desc limit :limit"), {"limit": BACKGROUND_BATCH}).all()
    found = {"swipe": 0, "waiting": 0, "sorted": 0}
    steps, items = [], []
    for upload in uploads:
        with engine.begin() as connection:
            faces = connection.execute(text("select id, dog_id, box, confirmed, review, group_key, candidates, (id in (select face_id from face_backgrounds where area is not null)) as checked from faces where upload_id = :id order by id"), {"id": upload.id}).all()
        try:
            gray = cv2.cvtColor(np.asarray(load(upload.web_key)), cv2.COLOR_RGB2GRAY)
        except Exception as error:
            print(f"background check failed upload={upload.id} {error}", flush=True)
            continue
        height, width = gray.shape
        tiles = [focus_of(gray[row * height // 4:(row + 1) * height // 4, column * width // 4:(column + 1) * width // 4]) for row in range(4) for column in range(4)]
        in_focus = max(tiles) or 1.0
        measures = {}
        for face in faces:
            if not face.box or len(face.box) != 4:
                continue
            left, top, right, bottom = face.box
            region = gray[max(int(top * height), 0):max(int(bottom * height), 1), max(int(left * width), 0):max(int(right * width), 1)]
            if region.size < 16:
                measures[face.id] = ((right - left) * (bottom - top), 0.0, (left + right) / 2, (top + bottom) / 2, True)
                continue
            measures[face.id] = ((right - left) * (bottom - top), focus_of(region), (left + right) / 2, (top + bottom) / 2, min(left, top) <= 0.01 or max(right, bottom) >= 0.99)
        largest = max((value[0] for value in measures.values()), default=0.0) or 1.0
        sharpest = max((value[1] for value in measures.values()), default=0.0) or 1.0
        prominence = {face_id: (area / largest) ** 0.5 * (sharpness / sharpest) ** 0.5 * (1.0 - 0.5 * min(1.0, ((x - 0.5) ** 2 + (y - 0.5) ** 2) ** 0.5 / 0.7071)) * (0.6 if cut and area < 0.25 else 1.0) for face_id, (area, sharpness, x, y, cut) in measures.items()}
        ranked = sorted(prominence, key=lambda face_id: -prominence[face_id])
        close = [face_id for face_id in ranked if prominence[face_id] >= SECOND_DOG * prominence[ranked[0]]] if ranked else []
        main = set(close) if len(close) >= MANY_DOGS else set(close[:2])
        with engine.begin() as connection:
            step = upload_step(connection, upload.id)
            aside = 0
            for face in faces:
                if face.checked or face.confirmed or face.review or face.id not in measures:
                    continue
                area, sharpness = measures[face.id][:2]
                background = len(measures) > 1 and face.id not in main or area < TINY_DOG or measures[face.id][4] and area < EDGE_DOG or area < SMALL_DOG and sharpness < MAIN_DOG_FOCUS * in_focus
                connection.execute(text("insert into face_backgrounds (face_id, area, sharpness, background) values (:id, :area, :sharpness, :background) on conflict (face_id) do update set area = excluded.area, sharpness = excluded.sharpness, background = excluded.background, checked_at = now()"), {"id": face.id, "area": area, "sharpness": sharpness, "background": background})
                if not background:
                    continue
                found["sorted" if face.dog_id else "swipe" if face.group_key is None and len(face.candidates or []) == 2 else "waiting"] += 1
                aside += 1
                connection.execute(text("update faces set excluded = 'background', group_key = -3, candidates = '{}', dog_id = null, predicted_dog_id = null where id = :id"), {"id": face.id})
                if face.dog_id and not connection.execute(text("select 1 from faces where upload_id = :upload and dog_id = :dog and id <> :id"), {"upload": upload.id, "dog": face.dog_id, "id": face.id}).first():
                    connection.execute(text("delete from dog_photos p where p.upload_id = :upload and p.dog_id = :dog and not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id)"), {"upload": upload.id, "dog": face.dog_id})
            if aside:
                steps.append(step)
                items.append({"upload": upload.id, "before": step["dogs"], "after": sorted(connection.execute(text("select distinct dog_id from dog_photos where upload_id = :id"), {"id": upload.id}).scalars().all()), "note": "Dog in the background, not the main one: no longer asked about"})
    if items:
        with engine.begin() as connection:
            connection.execute(text("insert into change_log (actor, source, kind, title, count, steps, items) values ('Main dog check', 'script', 'background', :title, :count, :steps, :items)"), {"title": f"Set aside background dogs in {len(items)} photo{'' if len(items) == 1 else 's'}", "count": len(items), "steps": json.dumps(steps), "items": json.dumps(items)})
    if any(found.values()):
        print(f"set aside dogs that are not the main dogs of the photo swipe={found['swipe']} waiting={found['waiting']} newly_sorted={found['sorted']} uploads_checked={len(uploads)}", flush=True)
    return len(uploads) == BACKGROUND_BATCH


def recheck_ties(connection):
    if connection.execute(text("select 1 from recognizer_settings where name = 'tie_recheck'")).first():
        return
    connection.execute(text("create table if not exists tie_rechecks (face_id integer primary key, dog_id integer not null, second_id integer not null, gap real not null, created_at timestamptz not null default now())"))
    rows = connection.execute(text("select id, dog_id, vector from faces where dog_id is not null and not review and excluded = ''")).all()
    if len(rows) < 20:
        return
    ids = np.array([row.id for row in rows])
    labels = np.array([row.dog_id for row in rows])
    matrix = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
    dogs = np.unique(labels)
    auto = connection.execute(text("select f.id, f.upload_id, f.dog_id, f.vector from faces f join uploads u on u.id = f.upload_id where f.dog_id is not null and f.dog_id = f.predicted_dog_id and not f.confirmed and not f.review and f.excluded = '' and u.archived_at is null")).all()
    moved = 0
    for face in auto:
        sims = matrix @ np.frombuffer(face.vector, dtype=np.float32)
        sims[ids == face.id] = -2.0
        scores = np.array([sims[labels == dog_id].max() for dog_id in dogs])
        order = np.argsort(-scores)
        if len(order) < 2 or int(dogs[order[0]]) != face.dog_id or scores[order[0]] - scores[order[1]] >= TIE_GAP:
            continue
        second = int(dogs[order[1]])
        connection.execute(text("insert into tie_rechecks (face_id, dog_id, second_id, gap) values (:id, :dog, :second, :gap) on conflict do nothing"), {"id": face.id, "dog": face.dog_id, "second": second, "gap": float(scores[order[0]] - scores[order[1]])})
        connection.execute(text("update faces set dog_id = null, predicted_dog_id = null, group_key = null, candidates = :candidates where id = :id"), {"candidates": [face.dog_id, second], "id": face.id})
        if not connection.execute(text("select 1 from faces where upload_id = :upload and dog_id = :dog"), {"upload": face.upload_id, "dog": face.dog_id}).first():
            connection.execute(text("delete from dog_photos p where p.upload_id = :upload and p.dog_id = :dog and not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id)"), {"upload": face.upload_id, "dog": face.dog_id})
        moved += 1
    connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('tie_recheck', 1, now())"))
    print(f"sent close calls back to the swipe count={moved} of {len(auto)} gap={TIE_GAP}", flush=True)


def reference_audit(connection, match):
    if connection.execute(text("select 1 from recognizer_settings where name = 'reference_audit'")).first():
        return
    if not connection.execute(text("select to_regclass('change_log')")).scalar() or not connection.execute(text("select 1 from change_log where snapshot = 'snap_before_reference_audit'")).first():
        print("reference audit waiting for the snapshot", flush=True)
        return
    connection.execute(text("create table if not exists reference_audits (face_id integer primary key, old_dog integer, new_dog integer, action varchar(10) not null, gap real not null, created_at timestamptz not null default now())"))
    rows = connection.execute(text("select id, dog_id, vector, reference from faces where dog_id is not null and confirmed and not review and excluded = ''")).all()
    names = dict(connection.execute(text("select id, name from dogs")).all())
    ids = np.array([row.id for row in rows])
    labels = np.array([row.dog_id for row in rows])
    anchors = np.array([bool(row.reference) for row in rows])
    matrix = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
    dogs = np.unique(labels)
    counts = {int(dog_id): int((anchors & (labels == dog_id)).sum()) for dog_id in dogs}
    ready = {dog_id for dog_id, count in counts.items() if count >= REFERENCE_MIN}
    waiting_before = connection.execute(text("select count(*) from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.group_key is null and cardinality(f.candidates) = 2 and u.archived_at is null")).scalar()
    faces = connection.execute(text("select f.id, f.upload_id, f.dog_id, f.vector, f.confirmed from faces f join uploads u on u.id = f.upload_id where f.dog_id is not null and not f.review and f.excluded = '' and u.archived_at is null")).all()
    moved = swiped = flagged = 0
    steps, notes = {}, {}
    for face in faces:
        if face.dog_id not in ready:
            continue
        sims = matrix @ np.frombuffer(face.vector, dtype=np.float32)
        sims[ids == face.id] = -2.0
        scores = {}
        for dog_id in ready:
            mask = labels == dog_id
            scores[dog_id] = REFERENCE_WEIGHT * float(sims[mask & anchors].max()) + (1 - REFERENCE_WEIGHT) * float(sims[mask].max())
        top = max(scores, key=scores.get)
        gap = scores[top] - scores[face.dog_id]
        if top == face.dog_id or gap <= 0 or face.confirmed and gap < TIE_GAP:
            continue
        if face.upload_id not in steps:
            steps[face.upload_id] = upload_step(connection, face.upload_id)
        notes[face.upload_id] = f"{'Marked for review' if face.confirmed else 'Moved' if gap >= TIE_GAP and scores[top] >= match else 'Back to the swipe'}: looks more like {names.get(top, top)} (by {gap:.2f})"
        if face.confirmed:
            if gap >= TIE_GAP:
                connection.execute(text("update faces set review = true, predicted_dog_id = :top where id = :id"), {"top": top, "id": face.id})
                connection.execute(text("insert into reference_audits (face_id, old_dog, new_dog, action, gap) values (:id, :old, :new, 'review', :gap) on conflict do nothing"), {"id": face.id, "old": face.dog_id, "new": top, "gap": gap})
                flagged += 1
            continue
        action = "move" if gap >= TIE_GAP and scores[top] >= match else "swipe"
        connection.execute(text("insert into reference_audits (face_id, old_dog, new_dog, action, gap) values (:id, :old, :new, :action, :gap) on conflict do nothing"), {"id": face.id, "old": face.dog_id, "new": top, "action": action, "gap": gap})
        if action == "move":
            connection.execute(text("update faces set dog_id = :top, predicted_dog_id = :top where id = :id"), {"top": top, "id": face.id})
            link(connection, face.upload_id, top)
            moved += 1
        else:
            connection.execute(text("update faces set dog_id = null, predicted_dog_id = null, group_key = null, candidates = :candidates where id = :id"), {"candidates": [top, face.dog_id], "id": face.id})
            swiped += 1
        if not connection.execute(text("select 1 from faces where upload_id = :upload and dog_id = :dog"), {"upload": face.upload_id, "dog": face.dog_id}).first():
            connection.execute(text("delete from dog_photos p where p.upload_id = :upload and p.dog_id = :dog and not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id)"), {"upload": face.upload_id, "dog": face.dog_id})
    waiting_after = connection.execute(text("select count(*) from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.group_key is null and cardinality(f.candidates) = 2 and u.archived_at is null")).scalar()
    if steps:
        items = [{"upload": upload_id, "before": step["dogs"], "after": sorted(connection.execute(text("select distinct dog_id from dog_photos where upload_id = :id"), {"id": upload_id}).scalars().all()), "note": notes[upload_id]} for upload_id, step in steps.items()]
        connection.execute(text("insert into change_log (actor, source, kind, title, count, steps, items) values ('Reference recheck', 'script', 'reference_audit', :title, :count, :steps, :items)"), {"title": f"Reference recheck: {moved} moved, {swiped} back to the swipe, {flagged} to review", "count": len(items), "steps": json.dumps(list(steps.values())), "items": json.dumps(items)})
    lacking = sorted(names.get(dog_id, str(dog_id)) for dog_id in set(names) if counts.get(dog_id, 0) < REFERENCE_MIN)
    connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('reference_audit', 1, now())"))
    print(f"reference audit checked={len(faces)} moved={moved} to_swipe={swiped} confirmed_flagged_for_review={flagged} swipe_before={waiting_before} swipe_after={waiting_after} dogs_ready={len(ready)} lacking_references={lacking}", flush=True)


def score_photos(engine):
    with engine.begin() as connection:
        rows = connection.execute(text("select id, web_key from uploads where clip is null and status <> 'pending' and archived_at is null order by id desc limit :limit"), {"limit": CLIP_BATCH}).all()
    started = time.perf_counter()
    for row in rows:
        try:
            with torch.no_grad():
                output = clip_model.get_image_features(**clip_processor(images=[load(row.web_key)], return_tensors="pt"))
            vector = getattr(output, "pooler_output", output)[0].numpy()
            vector = (vector / np.linalg.norm(vector)).astype(np.float32)
            logits = 100 * (prompt_matrix @ vector)
            scores = {name: round(float(1 / (1 + np.exp(logits[index * 2 + 1] - logits[index * 2]))), 3) for index, name in enumerate(CLIP_PROMPTS)}
            appeal = sum(CLIP_WEIGHTS[name] * scores[name] for name in scores)
            values = {"clip": vector.tobytes(), "appeal": appeal, "scores": json.dumps(scores), "id": row.id}
        except Exception as error:
            print(f"clip failed upload={row.id} {error}", flush=True)
            values = {"clip": b"", "appeal": -1.0, "scores": "{}", "id": row.id}
        with engine.begin() as connection:
            connection.execute(text("update uploads set clip = :clip, appeal = :appeal, clip_scores = :scores where id = :id"), values)
    if rows:
        print(f"clip scored photos={len(rows)} ms_each={(time.perf_counter() - started) * 1000 / len(rows):.0f}", flush=True)
    return len(rows) == CLIP_BATCH


def photo_tags(client, web_key):
    data = jpeg(load(web_key), TAG_SIZE, 85)
    width, height = Image.open(io.BytesIO(data)).size
    answer = client.messages.create(
        model=TAG_MODEL,
        max_tokens=4000,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": TAG_SCHEMA}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(data).decode("ascii")}},
            {"type": "text", "text": TAG_PROMPT.format(width=width, height=height)},
        ]}],
    )
    tags = json.loads(next(block.text for block in reversed(answer.content) if block.type == "text")) if answer.stop_reason == "end_turn" else {}
    for name in ("face", "body") if tags else ():
        box = [round(min(max(tags[name][side] / size, 0.0), 1.0), 4) for side, size in (("left", width), ("top", height), ("right", width), ("bottom", height))]
        tags[name] = box if box[2] > box[0] and box[3] > box[1] else None
    return tags, answer.usage.input_tokens, answer.usage.output_tokens


def tag_photos(engine):
    if not os.getenv("ANTHROPIC_API_KEY"):
        return False
    with engine.begin() as connection:
        if not connection.execute(text("select 1 from information_schema.columns where table_name = 'uploads' and column_name = 'tagged_at'")).first():
            return False
        room = TAG_DAILY_MAX - connection.execute(text("select count(*) from uploads where tagged_at > now() - interval '1 day'")).scalar()
        rows = connection.execute(text("select id, web_key from uploads where tagged_at is null and status = 'done' and coalesce(people, 0) = 0 and archived_at is null order by liked desc, id desc limit :limit"), {"limit": max(min(TAG_BATCH, room), 0)}).all()
    if not rows:
        return False
    client = anthropic.Anthropic(timeout=60.0)
    saved = empty = failed = tokens_in = tokens_out = 0
    with ThreadPoolExecutor(max_workers=TAG_WORKERS) as pool:
        for row, job in [(row, pool.submit(photo_tags, client, row.web_key)) for row in rows]:
            try:
                tags, read, written = job.result()
            except Exception as error:
                failed += 1
                if failed == 1:
                    print(f"photo tags failed upload={row.id} {type(error).__name__} {str(error)[:300]}", flush=True)
                continue
            with engine.begin() as connection:
                connection.execute(text("update uploads set tags = :tags, tagged_at = now() where id = :id"), {"tags": json.dumps(tags), "id": row.id})
            saved, empty, tokens_in, tokens_out = saved + 1, empty + (not tags), tokens_in + read, tokens_out + written
    print(f"photo tags saved={saved} without_answer={empty} failed={failed} tokens_in={tokens_in} tokens_out={tokens_out} model={TAG_MODEL}", flush=True)
    return len(rows) == TAG_BATCH and not failed


def find_people(engine):
    if face_finder is None:
        return False
    with engine.begin() as connection:
        connection.execute(text("create table if not exists person_face_examples (person_id integer not null, upload_id integer not null, vector bytea not null, score real not null, primary key (person_id, upload_id))"))
        connection.execute(text("delete from person_face_examples where person_id not in (select id from people where faces_on and active)"))
        if not connection.execute(text("select 1 from recognizer_settings where name = 'people_v2'")).first():
            before = connection.execute(text("select p.name, count(pp.id) from people p join person_photos pp on pp.person_id = p.id and not pp.hidden group by p.name order by p.name")).all()
            print(f"people before {', '.join(f'{name}={count}' for name, count in before) or 'none'}", flush=True)
            connection.execute(text("update uploads set people_scanned_at = null where people > 0"))
            connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('people_v2', 1, now())"))
        pending = connection.execute(text("select id, image_key from person_refs where found is null order by id")).all()
    for ref in pending:
        try:
            found = faces_in(load(ref.image_key))
        except Exception as error:
            print(f"person example failed ref={ref.id} {error}", flush=True)
            found = []
        with engine.begin() as connection:
            if found:
                connection.execute(text("update person_refs set vector = :vector, found = true, ready_at = now() where id = :id"), {"vector": max(found, key=lambda item: item[0])[1].astype(np.float32).tobytes(), "id": ref.id})
            else:
                connection.execute(text("update person_refs set found = false where id = :id"), {"id": ref.id})
    with engine.begin() as connection:
        refs = connection.execute(text("select r.person_id, r.vector, r.ready_at from person_refs r join people p on p.id = r.person_id where p.faces_on and p.active and r.found")).all()
        if not refs:
            return False
        examples = connection.execute(text("select e.person_id, e.vector from person_face_examples e")).all()
        uploads = connection.execute(text("select id, web_key, coalesce(taken_at, created_at) as moment from uploads where people > 0 and (people_scanned_at is null or people_scanned_at < :latest) order by coalesce(taken_at, created_at) desc, id desc limit :limit"), {"latest": max(ref.ready_at for ref in refs), "limit": PEOPLE_BATCH}).all()
        tagged = {(row.person_id, row.upload_id) for row in connection.execute(text("select person_id, upload_id from person_photos where upload_id = any(:ids)"), {"ids": [upload.id for upload in uploads]})}
    owners = np.array([ref.person_id for ref in refs] + [example.person_id for example in examples])
    matrix = np.stack([np.frombuffer(ref.vector, dtype=np.float32) for ref in refs] + [np.frombuffer(example.vector, dtype=np.float32) for example in examples])
    scanned = []
    for upload in uploads:
        try:
            image = load(upload.web_key)
            pixels = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
            face_finder.setInputSize((pixels.shape[1], pixels.shape[0]))
            _, detected = face_finder.detect(pixels)
            faces = []
            for face in detected if detected is not None else []:
                vector = face_reader.feature(face_reader.alignCrop(pixels, face)).flatten()
                faces.append(((float(face[0] + face[2] / 2), float(face[1] + face[3] / 2)), vector / np.linalg.norm(vector)))
            people = segmenter.predict(image, classes=[PERSON_CLASS], conf=PERSON_CONFIDENCE, verbose=False)[0].boxes.xyxy.tolist()
            bodies = []
            for left, top, right, bottom in people:
                if (right - left) * (bottom - top) < 0.02 * image.width * image.height:
                    continue
                with torch.no_grad():
                    body = model(**processor(images=[image.crop((int(left), int(top), int(right), int(bottom)))], return_tensors="pt")).last_hidden_state[0, 0].numpy()
                bodies.append(((left, top, right, bottom), body / np.linalg.norm(body)))
        except Exception as error:
            print(f"people search failed upload={upload.id} {error}", flush=True)
            faces, bodies = [], []
        matched = []
        for (x, y), vector in faces:
            scores = matrix @ vector
            best = int(scores.argmax())
            if scores[best] >= FACE_MATCH:
                body = next((index for index, ((left, top, right, bottom), _) in enumerate(bodies) if left <= x <= right and top <= y <= bottom), None)
                matched.append((int(owners[best]), float(scores[best]), vector, body))
        scanned.append((upload, matched, bodies))
    anchors = {}
    for upload, matched, bodies in scanned:
        for person_id, _, _, body in matched:
            if body is not None:
                anchors.setdefault(upload.moment.date(), []).append((person_id, upload.id, bodies[body][1]))
    right = checked = 0
    for day, items in anchors.items():
        for person_id, upload_id, vector in items:
            others = [(other, float(candidate @ vector)) for other, other_upload, candidate in items if other_upload != upload_id]
            best = {}
            for other, score in others:
                best[other] = max(best.get(other, -1.0), score)
            ranked = sorted(best.items(), key=lambda item: -item[1])
            if ranked and ranked[0][1] >= BODY_MATCH and (len(ranked) < 2 or ranked[0][1] - ranked[1][1] >= BODY_MARGIN):
                checked += 1
                right += ranked[0][0] == person_id
    found = {"face": 0, "body": 0}
    with engine.begin() as connection:
        for upload, matched, bodies in scanned:
            used = set()
            for person_id, score, vector, body in matched:
                found["face"] += connection.execute(text("insert into person_photos (person_id, upload_id, score, hidden, method, created_at) select :person_id, :upload_id, :score, false, 'face', now() where exists (select 1 from people where id = :person_id and faces_on) on conflict (person_id, upload_id) do nothing"), {"person_id": person_id, "upload_id": upload.id, "score": score}).rowcount
                used.add(body)
                if score >= FACE_EXAMPLE:
                    connection.execute(text("insert into person_face_examples (person_id, upload_id, vector, score) values (:person_id, :upload_id, :vector, :score) on conflict do nothing"), {"person_id": person_id, "upload_id": upload.id, "vector": vector.astype(np.float32).tobytes(), "score": score})
            day = anchors.get(upload.moment.date(), [])
            for index, (_, vector) in enumerate(bodies):
                if index in used or not day:
                    continue
                best = {}
                for person_id, upload_id, candidate in day:
                    if upload_id != upload.id:
                        best[person_id] = max(best.get(person_id, -1.0), float(candidate @ vector))
                ranked = sorted(best.items(), key=lambda item: -item[1])
                if ranked and ranked[0][1] >= BODY_MATCH and (len(ranked) < 2 or ranked[0][1] - ranked[1][1] >= BODY_MARGIN) and (ranked[0][0], upload.id) not in tagged:
                    found["body"] += connection.execute(text("insert into person_photos (person_id, upload_id, score, hidden, method, created_at) select :person_id, :upload_id, :score, false, 'body', now() where exists (select 1 from people where id = :person_id and faces_on) on conflict (person_id, upload_id) do nothing"), {"person_id": ranked[0][0], "upload_id": upload.id, "score": ranked[0][1]}).rowcount
            connection.execute(text("update uploads set people_scanned_at = now() where id = :id"), {"id": upload.id})
        connection.execute(text("delete from person_face_examples e where (select count(*) from person_face_examples o where o.person_id = e.person_id and o.score > e.score) >= :keep"), {"keep": FACE_EXAMPLES_MAX})
        if uploads:
            totals = connection.execute(text("select p.name, count(pp.id) filter (where pp.method = 'face'), count(pp.id) filter (where pp.method = 'body') from people p join person_photos pp on pp.person_id = p.id and not pp.hidden group by p.name order by p.name")).all()
            print(f"people search examples={len(pending)} uploads={len(uploads)} new_by_face={found['face']} new_by_clothes={found['body']} clothes_check_right={right} of {checked} now {', '.join(f'{name}: face={face} clothes={body}' for name, face, body in totals)}", flush=True)
    return len(uploads) == PEOPLE_BATCH


def look_alikes(connection, refs):
    pairs = {frozenset(row) for row in connection.execute(text("select dog_a, dog_b from look_alikes")).all()} if connection.execute(text("select to_regclass('look_alikes')")).scalar() else set()
    dogs = sorted({dog_id for dog_id, _, _ in refs})
    centres = {dog_id: np.mean([ref for owner, ref, _ in refs if owner == dog_id], axis=0) for dog_id in dogs if sum(owner == dog_id for owner, _, _ in refs) >= REFERENCE_MIN}
    centres = {dog_id: centre / (np.linalg.norm(centre) or 1.0) for dog_id, centre in centres.items()}
    close = sorted(((float(centres[a] @ centres[b]), a, b) for index, a in enumerate(sorted(centres)) for b in sorted(centres)[index + 1:]), reverse=True)
    global lookalikes_logged
    if not lookalikes_logged:
        lookalikes_logged = True
        names = dict(connection.execute(text("select id, name from dogs")).all())
        print(f"look-alikes by hand={[(names.get(a), names.get(b)) for a, b in map(sorted, pairs)]} closest={[(names.get(a), names.get(b), round(sim, 3)) for sim, a, b in close[:8]]} auto_threshold={LOOKALIKE_SIM}", flush=True)
    return pairs | {frozenset((a, b)) for sim, a, b in close if sim >= LOOKALIKE_SIM}


def lookalike_recheck(connection, refs, twins, match):
    connection.execute(text("create table if not exists lookalike_checks (face_id integer not null, pair varchar(40) not null, primary key (face_id, pair))"))
    dogs = sorted({dog_id for pair in twins for dog_id in pair})
    if not dogs:
        return
    faces = connection.execute(text("select f.id, f.upload_id, f.dog_id, f.vector from faces f join uploads u on u.id = f.upload_id where f.dog_id = any(:dogs) and not f.confirmed and not f.review and f.excluded = '' and u.archived_at is null"), {"dogs": dogs}).all()
    names = dict(connection.execute(text("select id, name from dogs")).all())
    steps, items = [], []
    for face in faces:
        for pair in twins:
            key = "-".join(map(str, sorted(pair)))
            if face.dog_id not in pair or connection.execute(text("select 1 from lookalike_checks where face_id = :id and pair = :pair"), {"id": face.id, "pair": key}).first():
                continue
            connection.execute(text("insert into lookalike_checks (face_id, pair) values (:id, :pair)"), {"id": face.id, "pair": key})
            _, _, candidates = best_dog(np.frombuffer(face.vector, dtype=np.float32), refs, match, 0.0, {pair})
            if set(candidates) != set(pair):
                continue
            steps.append(upload_step(connection, face.upload_id))
            connection.execute(text("update faces set dog_id = null, predicted_dog_id = null, group_key = null, candidates = :candidates where id = :id"), {"candidates": candidates, "id": face.id})
            if not connection.execute(text("select 1 from faces where upload_id = :upload and dog_id = :dog"), {"upload": face.upload_id, "dog": face.dog_id}).first():
                connection.execute(text("delete from dog_photos p where p.upload_id = :upload and p.dog_id = :dog and not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id)"), {"upload": face.upload_id, "dog": face.dog_id})
            items.append({"upload": face.upload_id, "before": steps[-1]["dogs"], "after": sorted(connection.execute(text("select distinct dog_id from dog_photos where upload_id = :id"), {"id": face.upload_id}).scalars().all()), "note": f"Could be {' or '.join(names.get(dog_id, str(dog_id)) for dog_id in sorted(pair))}: look-alikes, so you decide in the swipe"})
            break
    if items:
        connection.execute(text("insert into change_log (actor, source, kind, title, count, steps, items) values ('Look-alike check', 'script', 'look_alike', :title, :count, :steps, :items)"), {"title": f"Sent {len(items)} look-alike photo{'' if len(items) == 1 else 's'} to the swipe", "count": len(items), "steps": json.dumps(steps), "items": json.dumps(items)})
        print(f"look-alike photos sent to the swipe count={len(items)}", flush=True)


def photo_dates(connection):
    connection.execute(text("alter table uploads add column if not exists photo_date timestamptz"))
    connection.execute(text("alter table uploads add column if not exists date_source varchar(20) not null default ''"))
    connection.execute(text("alter table uploads add column if not exists old_import boolean not null default false"))
    rows = connection.execute(text("select u.id, u.created_at, u.camera_taken_at, u.old_import, coalesce((select e.batch from upload_events e where e.upload_id = u.id and e.batch <> '' order by e.id limit 1), '') as batch from uploads u where u.status = 'pending' and u.photo_date is null")).all() if events_ready else []
    batches = {}
    for row in rows:
        batches.setdefault(row.batch or f"single {row.id}", []).append(row)
    for name, members in batches.items():
        whole = connection.execute(text("select u.created_at, u.camera_taken_at from uploads u where u.id in (select e.upload_id from upload_events e where e.batch = :batch and e.upload_id is not null)"), {"batch": name}).all() if not name.startswith("single ") else [(row.created_at, row.camera_taken_at) for row in members]
        plausible = lambda camera, uploaded: camera is not None and uploaded - timedelta(days=CAMERA_TRUST_DAYS) <= camera <= uploaded + timedelta(hours=1)
        odd = [camera for uploaded, camera in whole if camera is not None and not plausible(camera, uploaded)]
        shift = None
        if odd and len(odd) >= 0.8 * len(whole) and max(odd) - min(odd) <= timedelta(hours=BATCH_SPREAD_HOURS):
            shift = max(odd) - min(uploaded for uploaded, _ in whole)
        for row in members:
            if row.old_import and row.camera_taken_at is not None:
                moment, source = row.camera_taken_at, "old_photo"
            elif plausible(row.camera_taken_at, row.created_at):
                moment, source = row.camera_taken_at, "camera"
            elif row.camera_taken_at is not None and shift is not None:
                moment, source = row.camera_taken_at - shift, "camera_fixed"
            else:
                moment, source = row.created_at, "upload"
            connection.execute(text("update uploads set photo_date = :moment, date_source = :source, taken_at = case when :fixed then :moment else taken_at end where id = :id"), {"moment": moment, "source": source, "fixed": source == "camera_fixed", "id": row.id})
            if source == "camera_fixed":
                note(connection, row.id, "date_fixed", f"camera clock was about {abs(shift).days} days {abs(shift).seconds // 3600} h {'behind' if shift < timedelta(0) else 'ahead'} for the whole card; date set to {moment.astimezone(LOCAL_TZ):%b %d %H:%M}")
            elif source == "upload" and row.camera_taken_at is not None:
                note(connection, row.id, "date_fixed", f"camera date {row.camera_taken_at.astimezone(LOCAL_TZ):%b %d %Y %H:%M} doesn't fit the upload, so the upload date is used for sorting")


def dogs_here(connection, moment, cache):
    day = moment.astimezone(LOCAL_TZ).date()
    if day not in cache:
        cache[day] = set(connection.execute(text("""
            select d.id
            from dogs d
            where (
                (d.arrival is null or d.arrival - cast(:margin as integer) <= cast(:day as date))
                and (
                    d.present
                    or coalesce(d.departure, (select max(v.created_at at time zone :zone)::date from dog_visits v where v.dog_id = d.id and v.action = 'check_out'), (select max(coalesce(p.taken_at, p.created_at) at time zone :zone)::date from dog_photos p where p.dog_id = d.id)) + cast(:margin as integer) >= cast(:day as date)
                    or (d.departure is null and not exists (select 1 from dog_visits v where v.dog_id = d.id and v.action = 'check_out') and not exists (select 1 from dog_photos p where p.dog_id = d.id))
                )
            )
            or exists (
                select 1
                from faces f
                join uploads u on u.id = f.upload_id
                where f.dog_id = d.id
                    and f.confirmed
                    and (coalesce(u.photo_date, u.taken_at, u.created_at) at time zone :zone)::date between cast(:day as date) - cast(:margin as integer) and cast(:day as date) + cast(:margin as integer)
            )
        """), {"day": day, "margin": STAY_MARGIN_DAYS, "zone": TIME_ZONE}).scalars())
    return cache[day]


def stay_choice(vector, refs, here, match, margin, twins):
    everyone = best_dog(vector, refs, match, margin, twins)
    if not STAY_FILTER or not here:
        return everyone, None
    present = [ref for ref in refs if ref[0] in here]
    result = best_dog(vector, present, match, margin, twins)
    scores = {}
    for dog_id, ref, _ in refs:
        scores[dog_id] = max(scores.get(dog_id, -1.0), float(ref @ vector))
    away = max((dog_id for dog_id in scores if dog_id not in here), key=scores.get, default=None)
    best_here = max((scores[dog_id] for dog_id in scores if dog_id in here), default=-1.0)
    if away is not None and scores[away] >= match and scores[away] - best_here >= TIE_GAP:
        return (None, scores[away], []), away
    return result, None


def best_dog(vector, refs, match, margin, twins=frozenset()):
    if not refs:
        return None, 0.0, []
    everything, anchors, counts = {}, {}, {}
    for dog_id, ref, anchor in refs:
        value = float(ref @ vector)
        everything[dog_id] = max(everything.get(dog_id, -1.0), value)
        if anchor:
            anchors[dog_id] = max(anchors.get(dog_id, -1.0), value)
            counts[dog_id] = counts.get(dog_id, 0) + 1
    scores = {dog_id: REFERENCE_WEIGHT * anchors[dog_id] + (1 - REFERENCE_WEIGHT) * value if dog_id in anchors else value for dog_id, value in everything.items()}
    ranked = sorted(scores.items(), key=lambda item: -item[1])
    second = ranked[1][1] if len(ranked) > 1 else -1.0
    dog_id, score = ranked[0]
    twin = max((other for other in scores if frozenset((dog_id, other)) in twins), key=scores.get, default=None)
    if twin is not None and score - scores[twin] < LOOKALIKE_GAP and score >= match - SWIPE_BAND:
        return None, score, [dog_id, twin]
    if score >= match and score - second >= max(margin, TIE_GAP) and counts.get(dog_id, 0) >= REFERENCE_MIN:
        return dog_id, score, []
    return None, score, [ranked[0][0], ranked[1][0]] if len(ranked) > 1 and score >= match - SWIPE_BAND else []


def link(connection, upload_id: int, dog_id: int):
    connection.execute(text("""
        insert into dog_photos (dog_id, upload_id, filename, content_type, original_key, web_key, thumb_key, width, height, size_bytes, taken_at, camera_taken_at, indexed, created_at)
        select :dog_id, u.id, u.filename, u.content_type, u.original_key, u.web_key, u.thumb_key, u.width, u.height, u.size_bytes, u.taken_at, u.camera_taken_at, true, now()
        from uploads u
        where u.id = :upload_id and coalesce(u.people, 0) = 0 and not exists (select 1 from dog_photos p where p.upload_id = u.id and p.dog_id = :dog_id)
            and (select count(*) from faces o where o.upload_id = u.id and o.excluded = '') < :many
    """), {"dog_id": dog_id, "upload_id": upload_id, "many": MANY_DOGS})


def people_apart(connection):
    faces = connection.execute(text("update faces f set excluded = 'person', group_key = -1, candidates = '{}', predicted_dog_id = null from uploads u where u.id = f.upload_id and u.people > 0 and f.dog_id is null and f.excluded = '' returning f.upload_id")).scalars().all()
    kept = connection.execute(text("update uploads u set status = 'kept' where u.people > 0 and u.status = 'done' and u.archived_at is null and not exists (select 1 from dog_photos p where p.upload_id = u.id) returning id")).scalars().all()
    for upload_id in kept:
        note(connection, upload_id, "other_photos", "a person is in it with the dogs, kept with the people's photos and not sorted to a dog")
    uploads = connection.execute(text("select distinct p.upload_id from dog_photos p join uploads u on u.id = p.upload_id where u.people > 0 and not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id) order by p.upload_id")).scalars().all()
    steps, items = [], []
    for upload_id in uploads:
        step = upload_step(connection, upload_id)
        connection.execute(text("delete from dog_photos p where p.upload_id = :upload and not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id)"), {"upload": upload_id})
        connection.execute(text("update faces set excluded = 'person', group_key = -1, candidates = '{}', dog_id = null, predicted_dog_id = null where upload_id = :upload and not confirmed"), {"upload": upload_id})
        left = sorted(connection.execute(text("select distinct dog_id from dog_photos where upload_id = :id"), {"id": upload_id}).scalars().all())
        if not left:
            connection.execute(text("update uploads set status = 'kept' where id = :id and status = 'done'"), {"id": upload_id})
        note(connection, upload_id, "other_photos", "a person is in it, taken out of the dogs' photos and kept with the people's photos")
        steps.append(step)
        items.append({"upload": upload_id, "before": step["dogs"], "after": left, "note": "Photo with a person: taken out of the dogs' photos"})
    if items:
        connection.execute(text("insert into change_log (actor, source, kind, title, count, steps, items) values ('People rule', 'script', 'people', :title, :count, :steps, :items)"), {"title": f"Took {len(items)} photo{'' if len(items) == 1 else 's'} with people out of the dogs' photos", "count": len(items), "steps": json.dumps(steps), "items": json.dumps(items)})
    staying = connection.execute(text("select count(distinct p.upload_id) from dog_photos p join uploads u on u.id = p.upload_id where u.people > 0")).scalar()
    print(f"photos with people set apart faces={len(faces)} kept_with_people={len(kept)} taken_out_of_dogs={len(items)} still_with_a_dog_in_albums_or_covers={staying}", flush=True)


def many_dogs_apart(connection):
    if connection.execute(text("select 1 from recognizer_settings where name = 'many_dogs_apart'")).first():
        return
    keep = "not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id)"
    uploads = connection.execute(text(f"select distinct p.upload_id from dog_photos p join uploads u on u.id = p.upload_id where u.archived_at is null and (select count(*) from faces o where o.upload_id = p.upload_id and o.excluded = '') >= :many and {keep} order by p.upload_id"), {"many": MANY_DOGS}).scalars().all()
    steps, items = [], []
    for upload_id in uploads:
        step = upload_step(connection, upload_id)
        connection.execute(text(f"delete from dog_photos p where p.upload_id = :upload and {keep}"), {"upload": upload_id})
        connection.execute(text("update faces set group_key = -2, candidates = '{}', dog_id = null, predicted_dog_id = null where upload_id = :upload and excluded = '' and not confirmed"), {"upload": upload_id})
        left = sorted(connection.execute(text("select distinct dog_id from dog_photos where upload_id = :id"), {"id": upload_id}).scalars().all())
        note(connection, upload_id, "group", "more than one main dog, taken out of the dogs' photos and kept in All photos")
        steps.append(step)
        items.append({"upload": upload_id, "before": step["dogs"], "after": left, "note": "Photo with more than one main dog: taken out of the dogs' photos"})
    if items:
        connection.execute(text("insert into change_log (actor, source, kind, title, count, steps, items) values ('One dog rule', 'script', 'many_dogs', :title, :count, :steps, :items)"), {"title": f"Took {len(items)} photo{'' if len(items) == 1 else 's'} with more than one main dog out of the dogs' photos", "count": len(items), "steps": json.dumps(steps), "items": json.dumps(items)})
    connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('many_dogs_apart', 1, now())"))
    staying = connection.execute(text("select count(distinct p.upload_id) from dog_photos p join uploads u on u.id = p.upload_id where u.archived_at is null and (select count(*) from faces o where o.upload_id = p.upload_id and o.excluded = '') >= :many"), {"many": MANY_DOGS}).scalar()
    print(f"photos with more than one main dog taken out of dog galleries count={len(items)} still_in_albums_covers_liked_or_public={staying}", flush=True)


def refs_from(connection):
    return [(row.dog_id, np.frombuffer(row.vector, dtype=np.float32), row.reference) for row in connection.execute(text("select dog_id, vector, reference from faces where dog_id is not null and confirmed and not review and excluded = ''"))]


def pick_references(connection):
    rows = connection.execute(text("select id, dog_id, vector, pinned from faces where dog_id is not null and confirmed and not review and excluded = '' and not skip_reference order by dog_id, pinned desc, id")).all()
    chosen = []
    for dog_id in sorted({row.dog_id for row in rows}):
        group = [row for row in rows if row.dog_id == dog_id]
        vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in group])
        picked = [index for index, row in enumerate(group) if row.pinned][:REFERENCE_MAX]
        if not picked:
            centre = vectors.mean(axis=0)
            picked = [int(np.argmax(vectors @ centre))]
        while len(picked) < min(REFERENCE_MAX, len(group)):
            nearest = (vectors @ vectors[picked].T).max(axis=1)
            nearest[picked] = 2.0
            picked.append(int(np.argmin(nearest)))
        chosen.extend(group[index].id for index in picked)
    connection.execute(text("update faces set reference = (id = any(:ids)) where reference <> (id = any(:ids))"), {"ids": chosen})
    return len(chosen)


def pair_up(connection, refs):
    rows = connection.execute(text("select f.id, f.upload_id, f.dog_id, f.candidates, f.box, f.vector from faces f where f.excluded <> 'background' and f.upload_id in (select upload_id from faces where upload_id is not null and excluded <> 'background' group by upload_id having count(*) = 2) and f.upload_id in (select upload_id from faces where dog_id is null and predicted_dog_id is null and cardinality(candidates) = 2) order by f.upload_id, f.id")).all()
    photos = {}
    for row in rows:
        photos.setdefault(row.upload_id, []).append(row)
    labels = np.array([ref[0] for ref in refs])
    matrix = np.stack([ref[1] for ref in refs]) if refs else None
    paired = 0
    for upload_id, faces in photos.items():
        if len(faces) != 2 or matrix is None:
            continue
        first, second = faces
        if first.box and second.box and len(first.box) == 4 and len(second.box) == 4:
            overlap = max(0.0, min(first.box[2], second.box[2]) - max(first.box[0], second.box[0])) * max(0.0, min(first.box[3], second.box[3]) - max(first.box[1], second.box[1]))
            smaller = min((first.box[2] - first.box[0]) * (first.box[3] - first.box[1]), (second.box[2] - second.box[0]) * (second.box[3] - second.box[1]))
            if smaller > 0 and overlap / smaller > 0.6:
                continue
        named = [face for face in faces if face.dog_id is not None]
        if len(named) == 1:
            other = next(face for face in faces if face.dog_id is None)
            rest = [dog_id for dog_id in other.candidates if dog_id != named[0].dog_id]
            if named[0].dog_id in other.candidates and len(rest) == 1:
                choice = {other.id: rest[0]}
            else:
                continue
        elif not named and set(first.candidates) == set(second.candidates):
            a, b = first.candidates
            score = {(face.id, dog_id): float((matrix[labels == dog_id] @ np.frombuffer(face.vector, dtype=np.float32)).max()) for face in faces for dog_id in (a, b)}
            straight = score[(first.id, a)] + score[(second.id, b)]
            crossed = score[(first.id, b)] + score[(second.id, a)]
            choice = {first.id: a, second.id: b} if straight >= crossed else {first.id: b, second.id: a}
        else:
            continue
        for face_id, dog_id in choice.items():
            connection.execute(text("update faces set dog_id = :dog_id, predicted_dog_id = :dog_id, group_key = null, candidates = '{}' where id = :id"), {"dog_id": dog_id, "id": face_id})
            link(connection, upload_id, dog_id)
            paired += 1
    if paired:
        print(f"sorted dogs in two-dog photos where both choices were in the photo count={paired}", flush=True)


def calibrate(connection):
    rows = connection.execute(text("select dog_id, vector from faces where dog_id is not null and confirmed and excluded = ''")).all()
    labels = np.array([row.dog_id for row in rows])
    ids, counts = np.unique(labels, return_counts=True)
    if len(rows) < CALIBRATE_MIN or (counts >= 3).sum() < 3:
        return
    vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
    sims = vectors @ vectors.T
    np.fill_diagonal(sims, -1.0)
    per_dog = np.stack([sims[:, labels == dog_id].max(axis=1) for dog_id in ids], axis=1)
    ranked = np.sort(per_dog, axis=1)
    top, second = ranked[:, -1], ranked[:, -2]
    right = ids[per_dog.argmax(axis=1)] == labels
    others = np.sort(np.where(ids[None, :] == labels[:, None], -1.0, per_dog), axis=1)
    impostor, impostor_second = others[:, -1], others[:, -2]
    best = (-1, MATCH, MARGIN)
    fewest = (len(rows) * 3, 0, 0.95, 0.1)
    curve = {rate: (-1, 0.0, 0.0, 0) for rate in (0.01, 0.03, 0.05, 0.1)}
    for match in np.arange(0.40, 0.955, 0.01):
        for margin in (0.0, 0.02, 0.04, 0.06, 0.08, 0.1, 0.12, 0.15, 0.2):
            accepted = (top >= match) & (top - second >= margin)
            stranger = (impostor >= match) & (impostor - impostor_second >= margin)
            good = int((accepted & right).sum())
            wrong = int((accepted & ~right).sum() + stranger.sum())
            if wrong <= MAX_WRONG * 2 * len(rows) and good >= best[0]:
                best = (good, round(float(match), 2), margin)
            if (wrong, -good) < (fewest[0], -fewest[1]):
                fewest = (wrong, good, round(float(match), 2), margin)
            for rate in curve:
                if wrong <= rate * 2 * len(rows) and good >= curve[rate][0]:
                    curve[rate] = (good, round(float(match), 2), margin, wrong)
    print("calibration options " + " ".join(f"wrong{rate:.0%}:match={value[1]},margin={value[2]},right={value[0]},wrong={value[3]}" for rate, value in curve.items()), flush=True)
    if best[0] < 0:
        print(f"calibration found no limit under {MAX_WRONG:.0%} wrong; using the safest one, {fewest[0]} wrong of {len(rows)}", flush=True)
        best = fewest[1:]
    group = round(float(np.clip(np.quantile(impostor, 0.99) + 0.02, 0.65, GROUP_MAX)), 2)
    for name, value in (("match", best[1]), ("margin", best[2]), ("group", group)):
        connection.execute(text("insert into recognizer_settings (name, value, updated_at) values (:name, :value, now()) on conflict (name) do update set value = excluded.value, updated_at = now()"), {"name": name, "value": value})
    print(f"calibrated examples={len(rows)} dogs={len(ids)} match={best[1]} margin={best[2]} group={group} sorted_right={best[0]}", flush=True)


def diagnose(connection, match, margin):
    rows = connection.execute(text("select f.id, f.upload_id, f.vector, f.box, f.group_key, f.not_dogs, u.people, (select count(*) from faces o where o.upload_id = f.upload_id and o.dog_id is not null) as named from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.group_key > 0 and u.archived_at is null")).all()
    refs = connection.execute(text("select dog_id, vector from faces where dog_id is not null and not review and excluded = ''")).all()
    no_dog = connection.execute(text("select count(*), count(*) filter (where people > 0), count(*) filter (where sharpness < 60) from uploads where status = 'no_dog' and archived_at is null")).one()
    asking = connection.execute(text("select count(*), count(distinct f.upload_id) from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.group_key is null and cardinality(f.candidates) = 2 and u.archived_at is null")).one()
    print(f"diagnose swipe_faces={asking[0]} swipe_photos={asking[1]}", flush=True)
    names = dict(connection.execute(text("select id, name from dogs")).all())
    pairs = connection.execute(text("select least(f.candidates[1], f.candidates[2]) as a, greatest(f.candidates[1], f.candidates[2]) as b, count(*) as n, count(*) filter (where (select count(*) from faces o where o.upload_id = f.upload_id) = 1) as alone from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.group_key is null and cardinality(f.candidates) = 2 and u.archived_at is null group by 1, 2 order by 3 desc limit 12")).all()
    print("diagnose swipe_pairs " + "; ".join(f"{names.get(row.a, row.a)}/{names.get(row.b, row.b)}={row.n} (alone {row.alone})" for row in pairs), flush=True)
    sizes = connection.execute(text("select dogs, count(*) from (select f.id, (select count(*) from faces o where o.upload_id = f.upload_id and o.excluded <> 'background') as dogs from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.group_key is null and cardinality(f.candidates) = 2 and u.archived_at is null) x group by 1 order by 1")).all()
    print("diagnose swipe_by_dogs_in_photo " + " ".join(f"{row[0]}dogs={row[1]}" for row in sizes), flush=True)
    others = connection.execute(text("select (select count(*) from uploads where status = 'pending') as pending, (select count(*) from faces f join uploads u on u.id = f.upload_id where f.group_key = -2 and f.dog_id is null and u.archived_at is null) as pack_faces, (select count(distinct f.upload_id) from faces f join uploads u on u.id = f.upload_id where f.group_key = -2 and f.dog_id is null and u.archived_at is null) as pack_photos, (select count(*) from faces where review) as review, (select count(*) from uploads where archived_at is not null) as archived")).one()
    print(f"diagnose pending_uploads={others.pending} pack_faces={others.pack_faces} pack_photos={others.pack_photos} admin_review={others.review} archived={others.archived}", flush=True)
    known = connection.execute(text("select d.name, count(f.id) filter (where f.confirmed) as confirmed, count(f.id) as total from dogs d left join faces f on f.dog_id = d.id group by d.id order by 2 limit 10")).all()
    print("diagnose fewest_confirmed " + "; ".join(f"{row.name}={row.confirmed}/{row.total}" for row in known), flush=True)
    if not refs:
        return
    labels = np.array([ref.dog_id for ref in refs])
    matrix = np.stack([np.frombuffer(ref.vector, dtype=np.float32) for ref in refs])
    bins = {"would_match": 0, "near_two": 0, "70_80": 0, "60_70": 0, "under_60": 0}
    tiny = small = multi = people = 0
    groups = {}
    for row in rows:
        scores = matrix @ np.frombuffer(row.vector, dtype=np.float32)
        best = {}
        for dog_id, score in zip(labels.tolist(), scores.tolist()):
            if dog_id not in (row.not_dogs or []):
                best[dog_id] = max(best.get(dog_id, -1.0), score)
        ranked = sorted(best.values(), reverse=True) + [-1.0, -1.0]
        top, second = ranked[0], ranked[1]
        bins["would_match" if top >= match and top - second >= margin else "near_two" if top >= match - SWIPE_BAND else "70_80" if top >= 0.7 else "60_70" if top >= 0.6 else "under_60"] += 1
        area = (row.box[2] - row.box[0]) * (row.box[3] - row.box[1]) if row.box and len(row.box) == 4 else None
        tiny += area is not None and area < 0.03
        small += area is not None and 0.03 <= area < 0.1
        multi += row.named > 0
        people += (row.people or 0) > 0
        groups.setdefault(row.group_key, []).append(top)
    sizes = sorted((len(tops) for tops in groups.values()), reverse=True)
    new_dogs = [(len(tops), round(float(np.median(tops)), 2)) for tops in groups.values() if len(tops) >= 4 and np.median(tops) < 0.75]
    print(f"diagnose unnamed_faces={len(rows)} groups={len(groups)} singles={sum(size == 1 for size in sizes)} biggest={sizes[:8]} best_score={bins} tiny_dog={tiny} small_dog={small} photo_has_named_dog={multi} with_people={people} match={match} margin={margin}", flush=True)
    print(f"diagnose likely_new_dogs={sorted(new_dogs, reverse=True)[:10]} no_dog_photos={no_dog[0]} no_dog_with_people={no_dog[1]} no_dog_blurry={no_dog[2]}", flush=True)


def regroup(connection):
    group = connection.execute(text("select value from recognizer_settings where name = 'group'")).scalar() or GROUP
    faces = connection.execute(text("select id, group_key, vector from faces where dog_id is null and group_key > 0 and upload_id is not null order by id")).all()
    if len(faces) < 2:
        return
    matrix = np.stack([np.frombuffer(face.vector, dtype=np.float32) for face in faces])
    sims = matrix @ matrix.T
    keys = [None] * len(faces)
    for start in range(len(faces)):
        if keys[start] is not None:
            continue
        keys[start] = faces[start].id
        stack = [start]
        while stack:
            index = stack.pop()
            for other in np.nonzero(sims[index] >= group)[0].tolist():
                if keys[other] is None:
                    keys[other] = faces[start].id
                    stack.append(other)
    changed = [(face.id, key) for face, key in zip(faces, keys) if face.group_key != key]
    for face_id, key in changed:
        connection.execute(text("update faces set group_key = :key where id = :id"), {"key": key, "id": face_id})
    if changed:
        print(f"regrouped unnamed faces={len(faces)} groups={len(set(keys))} moved={len(changed)} limit={group}", flush=True)


def run():
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    more = False
    try:
        with engine.begin() as connection:
            global events_ready
            events_ready = bool(connection.execute(text("select to_regclass('upload_events')")).scalar())
            if not connection.execute(text("select 1 from information_schema.columns where table_name = 'person_photos' and column_name = 'method'")).first() or not connection.execute(text("select to_regclass('recognizer_settings')")).scalar():
                print("waiting for the app to update the database", flush=True)
                return
            if not connection.execute(text("select 1 from recognizer_settings where name = 'second_look'")).first():
                reset = connection.execute(text("update uploads set status = 'pending' where status = 'no_dog' and archived_at is null and not exists (select 1 from faces f where f.upload_id = uploads.id)")).rowcount
                connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('second_look', 1, now())"))
                print(f"second look queued uploads={reset}", flush=True)
            pick_references(connection)
            settings = dict(connection.execute(text("select name, value from recognizer_settings")).all())
            match, margin, group = settings.get("match", MATCH), settings.get("margin", MARGIN), settings.get("group", GROUP)
            photos = connection.execute(text("select id, dog_id, web_key from dog_photos where indexed = false and upload_id is null order by id")).all()
        for photo in photos:
            started = time.perf_counter()
            vectors, boxes, people = dogs_in(photo.web_key)
            with engine.begin() as connection:
                if vectors:
                    connection.execute(text("insert into faces (photo_id, dog_id, score, confirmed, box, vector, created_at) values (:photo_id, :dog_id, 1, true, :box, :vector, now())"), {"photo_id": photo.id, "dog_id": photo.dog_id, "box": boxes[0], "vector": vectors[0].astype(np.float32).tobytes()})
                connection.execute(text("update dog_photos set indexed = true, people = :people where id = :id"), {"people": people, "id": photo.id})
            print(f"indexed photo={photo.id} dogs={len(vectors)} people={people} ms={(time.perf_counter() - started) * 1000:.0f}", flush=True)
        with engine.begin() as connection:
            photo_dates(connection)
            uploads = connection.execute(text("select id, web_key, coalesce(photo_date, created_at) as moment, old_import from uploads where status = 'pending' order by id")).all()
        stays = {}
        for upload in uploads:
            started = time.perf_counter()
            try:
                vectors, boxes, people = dogs_in(upload.web_key)
            except Exception as error:
                with engine.begin() as connection:
                    note(connection, upload.id, "error", f"could not look for dogs: {error}; left waiting for the next run")
                continue
            with engine.begin() as connection:
                refs = refs_from(connection)
                twins = look_alikes(connection, refs)
                unnamed = [(row.group_key, np.frombuffer(row.vector, dtype=np.float32)) for row in connection.execute(text("select group_key, vector from faces where dog_id is null and group_key > 0"))]
                matched = []
                for vector, box in zip(vectors if people else [], boxes):
                    connection.execute(text("insert into faces (upload_id, group_key, excluded, score, box, vector, created_at) values (:upload_id, -1, 'person', 0, :box, :vector, now())"), {"upload_id": upload.id, "box": box, "vector": vector.astype(np.float32).tobytes()})
                here = None if upload.old_import else dogs_here(connection, upload.moment, stays)
                away_names = []
                for vector, box in zip(vectors if not people else [], boxes):
                    (dog_id, score, candidates), away = stay_choice(vector, refs, here, match, margin, twins) if len(vectors) < MANY_DOGS else ((None, 0.0, []), None)
                    group_key = None if len(vectors) < MANY_DOGS else -2
                    if away is not None:
                        away_names.append(away)
                    if dog_id is None and not candidates and group_key is None:
                        sims = [(key, float(ref @ vector)) for key, ref in unnamed]
                        key, sim = max(sims, key=lambda item: item[1], default=(None, 0.0))
                        group_key = key if sim >= group else None
                    face_id = connection.execute(text("insert into faces (upload_id, dog_id, predicted_dog_id, group_key, candidates, score, box, vector, created_at) values (:upload_id, :dog_id, :dog_id, :group_key, :candidates, :score, :box, :vector, now()) returning id"), {"upload_id": upload.id, "dog_id": dog_id, "group_key": group_key, "candidates": candidates, "score": score, "box": box, "vector": vector.astype(np.float32).tobytes()}).scalar()
                    if group_key == -2:
                        continue
                    if candidates:
                        matched.append("ask")
                    elif dog_id is None and group_key is None:
                        connection.execute(text("update faces set group_key = id where id = :id"), {"id": face_id})
                        unnamed.append((face_id, vector))
                    elif dog_id is None:
                        unnamed.append((group_key, vector))
                    else:
                        link(connection, upload.id, dog_id)
                        matched.append(f"{dog_id}:{score:.2f}")
                connection.execute(text("update uploads set status = :status, people = :people where id = :id"), {"status": "kept" if vectors and people else "done" if vectors else "no_dog", "people": people, "id": upload.id})
                if vectors and people:
                    note(connection, upload.id, "other_photos", f"{len(vectors)} dog{'' if len(vectors) == 1 else 's'} with {people} {'person' if people == 1 else 'people'}, kept with the people's photos and not sorted to a dog")
                    continue
                names = dict(connection.execute(text("select id, name from dogs where id = any(:ids)"), {"ids": [int(item.split(":")[0]) for item in matched if item != "ask"]}).all())
                found = [f"{names.get(int(item.split(':')[0]), 'dog')} ({float(item.split(':')[1]):.0%})" for item in matched if item != "ask"]
                asking, waiting = matched.count("ask"), len(vectors) - len(matched) if len(vectors) < MANY_DOGS else 0
                parts = [f"{len(vectors)} dog{'' if len(vectors) == 1 else 's'} found" if vectors else "no dog found", f"{people} people" if people else "", f"named {', '.join(found)}" if found else "", f"{asking} not sure, sent to the swipe" if asking else "", f"{waiting} unknown, waiting for a name" if waiting else "", "more than one dog, not sorted to a dog and kept in All photos unless the others turn out to be in the background" if len(vectors) >= MANY_DOGS else ""]
                note(connection, upload.id, "group" if len(vectors) >= MANY_DOGS else "recognized" if found else "swipe" if asking else "unnamed" if waiting else "no_dog", "; ".join(part for part in parts if part))
                if away_names:
                    gone = dict(connection.execute(text("select id, name from dogs where id = any(:ids)"), {"ids": away_names}).all())
                    note(connection, upload.id, "away_lookalike", f"looks like {', '.join(gone.get(dog_id, 'a dog') for dog_id in away_names)}, who wasn't here on {upload.moment.astimezone(LOCAL_TZ):%b %d}; left for a person to name in Unnamed instead of tagging")
            print(f"sorted upload={upload.id} dogs={len(vectors)} people={people} matched={','.join(matched) or '-'} ms={(time.perf_counter() - started) * 1000:.0f}", flush=True)
        with engine.begin() as connection:
            mode = connection.execute(text("select value from recognizer_settings where name = 'people_mode'")).scalar()
            if mode != PEOPLE_MODES.index(PEOPLE_MODE):
                connection.execute(text("update uploads set people = null where people > 0"))
                connection.execute(text("update dog_photos set people = null where people > 0"))
                connection.execute(text("insert into recognizer_settings (name, value, updated_at) values ('people_mode', :value, now()) on conflict (name) do update set value = excluded.value, updated_at = now()"), {"value": PEOPLE_MODES.index(PEOPLE_MODE)})
        more = clean_people(engine)
        with engine.begin() as connection:
            people_apart(connection)
            many_dogs_apart(connection)
        more = find_people(engine) or more
        more = tidy(engine) or more
        more = background_faces(engine) or more
        more = auto_fix(engine) or more
        more = photo_quality(engine) or more
        more = score_photos(engine) or more
        more = tag_photos(engine) or more
        with engine.begin() as connection:
            calibrate(connection)
            recheck_ties(connection)
            pick_references(connection)
            settings = dict(connection.execute(text("select name, value from recognizer_settings")).all())
            match, margin = settings.get("match", MATCH), settings.get("margin", MARGIN)
            reference_audit(connection, match)
            refs = refs_from(connection)
            twins = look_alikes(connection, refs)
            lookalike_recheck(connection, refs, twins, match)
            pack = 0
            stays = {}
            for face in connection.execute(text("select f.id, f.upload_id, f.vector, f.not_dogs, f.group_key, coalesce(u.photo_date, u.taken_at, u.created_at) as moment, u.old_import, (select count(*) from faces o where o.upload_id = f.upload_id and o.excluded <> 'background') as dogs from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.predicted_dog_id is null and f.upload_id is not null and (f.group_key > 0 or f.group_key = -2 or (f.group_key is null and cardinality(f.candidates) > 0))")).all():
                if face.dogs >= MANY_DOGS:
                    if face.group_key != -2:
                        connection.execute(text("update faces set candidates = '{}', group_key = -2 where id = :id"), {"id": face.id})
                        pack += 1
                    continue
                (dog_id, score, candidates), away = stay_choice(np.frombuffer(face.vector, dtype=np.float32), [ref for ref in refs if ref[0] not in face.not_dogs], None if face.old_import else dogs_here(connection, face.moment, stays), match, margin, twins)
                if away is not None and face.group_key is None and candidates:
                    candidates = []
                if dog_id is not None:
                    connection.execute(text("update faces set dog_id = :dog_id, predicted_dog_id = :dog_id, group_key = null, candidates = '{}', score = :score where id = :id"), {"dog_id": dog_id, "score": score, "id": face.id})
                    link(connection, face.upload_id, dog_id)
                    print(f"rematched face={face.id} dog={dog_id} score={score:.2f}", flush=True)
                else:
                    connection.execute(text("update faces set candidates = :candidates, group_key = :group_key, score = :score where id = :id"), {"candidates": candidates, "group_key": None if candidates else (face.group_key or face.id), "score": score, "id": face.id})
            if pack:
                print(f"set aside faces in photos with {MANY_DOGS} or more dogs count={pack}", flush=True)
            pair_up(connection, refs)
            waiting = connection.execute(text("select count(*), count(distinct f.upload_id) from faces f join uploads u on u.id = f.upload_id where f.dog_id is null and f.group_key is null and cardinality(f.candidates) = 2 and u.archived_at is null")).one()
            print(f"swipe now faces={waiting[0]} photos={waiting[1]}", flush=True)
            regroup(connection)
            global diagnosed
            if not diagnosed:
                diagnosed = True
                diagnose(connection, match, margin)
                several = connection.execute(text("select count(distinct p.upload_id) filter (where not p.liked and not p.public and not exists (select 1 from album_items a where a.photo_id = p.id) and not exists (select 1 from dogs d where d.cover_photo_id = p.id)), count(distinct p.upload_id) filter (where exists (select 1 from faces c where c.upload_id = p.upload_id and c.confirmed)), count(distinct p.upload_id), count(*) from dog_photos p join uploads u on u.id = p.upload_id where u.archived_at is null and (select count(*) from faces o where o.upload_id = p.upload_id and o.excluded = '') >= :many"), {"many": MANY_DOGS}).one()
                print(f"photos with {MANY_DOGS} or more main dogs already in dog galleries photos={several[2]} gallery_entries={several[3]} movable={several[0]} with_a_dog_named_by_hand={several[1]}", flush=True)
        with engine.begin() as connection:
            missing = connection.execute(text("select u.id, u.web_key, array_agg(f.id order by f.id) as faces from uploads u join faces f on f.upload_id = u.id where f.box is null group by u.id order by u.id desc limit :limit"), {"limit": BOX_BATCH}).all()
        for upload in missing:
            image, boxes = boxes_in(upload.web_key)
            with engine.begin() as connection:
                total = connection.execute(text("select count(*) from faces where upload_id = :id"), {"id": upload.id}).scalar()
                ids = connection.execute(text("select id from faces where upload_id = :id order by id"), {"id": upload.id}).scalars().all()
                for face_id, (left, top, right, bottom) in zip(ids, boxes):
                    connection.execute(text("update faces set box = :box where id = :id and box is null"), {"box": [left / image.width, top / image.height, right / image.width, bottom / image.height], "id": face_id})
                if len(boxes) < total:
                    connection.execute(text("update faces set box = '{}' where upload_id = :id and box is null"), {"id": upload.id})
        if missing:
            print(f"boxes added uploads={len(missing)}", flush=True)
        more = more or len(missing) == BOX_BATCH
    finally:
        engine.dispose()
        lock.release()
    if more and lock.acquire(blocking=False):
        threading.Thread(target=run, daemon=True).start()


@app.on_event("startup")
def startup():
    if face_finder is not None:
        from ultralytics.utils import ASSETS
        print(f"face check sample_faces={len(faces_in(Image.open(ASSETS / 'zidane.jpg').convert('RGB')))}", flush=True)
    if lock.acquire(blocking=False):
        threading.Thread(target=run, daemon=True).start()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/process")
def process():
    if not lock.acquire(blocking=False):
        return {"started": False}
    threading.Thread(target=run, daemon=True).start()
    return {"started": True}
