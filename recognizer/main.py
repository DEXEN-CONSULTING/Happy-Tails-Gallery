import io
import os
import threading
import time

import boto3
import numpy as np
import torch
from botocore.config import Config
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import create_engine, text
from transformers import AutoImageProcessor, AutoModel
from ultralytics import YOLO

DATABASE_URL = os.getenv("DATABASE_URL", "").replace("postgres://", "postgresql+psycopg://", 1).replace("postgresql://", "postgresql+psycopg://", 1)
MATCH = float(os.getenv("MATCH_THRESHOLD", "0.72"))
MARGIN = float(os.getenv("MATCH_MARGIN", "0.03"))
GROUP = float(os.getenv("GROUP_THRESHOLD", "0.75"))
CONFIDENCE = float(os.getenv("DOG_CONFIDENCE", "0.35"))
CALIBRATE_MIN = int(os.getenv("CALIBRATE_MIN", "30"))
SWIPE_BAND = float(os.getenv("SWIPE_BAND", "0.12"))
BOX_BATCH = int(os.getenv("BOX_BATCH", "150"))
MAX_WRONG = float(os.getenv("MAX_WRONG_RATE", "0.01"))
DOG_CLASS = 16

torch.set_num_threads(int(os.getenv("THREADS", "2")))
detector = YOLO("yolov8n.pt")
processor = AutoImageProcessor.from_pretrained("facebook/dinov2-small")
model = AutoModel.from_pretrained("facebook/dinov2-small").eval()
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
    return image, sorted(result.boxes.xyxy.tolist(), key=lambda box: -(box[2] - box[0]) * (box[3] - box[1]))


def dogs_in(key: str):
    image, boxes = boxes_in(key)
    crops = []
    for left, top, right, bottom in boxes:
        margin_x, margin_y = (right - left) * 0.08, (bottom - top) * 0.08
        crops.append(image.crop((max(0, left - margin_x), max(0, top - margin_y), min(image.width, right + margin_x), min(image.height, bottom + margin_y))))
    if not crops:
        return [], []
    with torch.no_grad():
        vectors = model(**processor(images=crops, return_tensors="pt")).last_hidden_state[:, 0].numpy()
    return list(vectors / np.linalg.norm(vectors, axis=1, keepdims=True)), [[left / image.width, top / image.height, right / image.width, bottom / image.height] for left, top, right, bottom in boxes]


def best_dog(vector, refs, match, margin):
    if not refs:
        return None, 0.0, []
    scores = {}
    for dog_id, ref in refs:
        scores[dog_id] = max(scores.get(dog_id, -1.0), float(ref @ vector))
    ranked = sorted(scores.items(), key=lambda item: -item[1])
    second = ranked[1][1] if len(ranked) > 1 else -1.0
    dog_id, score = ranked[0]
    if score >= match and score - second >= margin:
        return dog_id, score, []
    return None, score, [ranked[0][0], ranked[1][0]] if len(ranked) > 1 and score >= match - SWIPE_BAND else []


def link(connection, upload_id: int, dog_id: int):
    connection.execute(text("""
        insert into dog_photos (dog_id, upload_id, filename, content_type, original_key, web_key, thumb_key, width, height, size_bytes, taken_at, camera_taken_at, indexed, created_at)
        select :dog_id, u.id, u.filename, u.content_type, u.original_key, u.web_key, u.thumb_key, u.width, u.height, u.size_bytes, u.taken_at, u.camera_taken_at, true, now()
        from uploads u
        where u.id = :upload_id and not exists (select 1 from dog_photos p where p.upload_id = u.id and p.dog_id = :dog_id)
    """), {"dog_id": dog_id, "upload_id": upload_id})


def refs_from(connection):
    return [(row.dog_id, np.frombuffer(row.vector, dtype=np.float32)) for row in connection.execute(text("select dog_id, vector from faces where dog_id is not null and not review"))]


def calibrate(connection):
    rows = connection.execute(text("select dog_id, vector from faces where dog_id is not null and confirmed")).all()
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
    for match in np.arange(0.60, 0.905, 0.01):
        for margin in (0.0, 0.02, 0.04, 0.06, 0.08):
            accepted = (top >= match) & (top - second >= margin)
            stranger = (impostor >= match) & (impostor - impostor_second >= margin)
            good = int((accepted & right).sum())
            if (accepted & ~right).sum() + stranger.sum() <= MAX_WRONG * 2 * len(rows) and good >= best[0]:
                best = (good, round(float(match), 2), margin)
    group = round(float(np.clip(np.quantile(impostor, 0.99) + 0.02, 0.65, 0.9)), 2)
    for name, value in (("match", best[1]), ("margin", best[2]), ("group", group)):
        connection.execute(text("insert into recognizer_settings (name, value, updated_at) values (:name, :value, now()) on conflict (name) do update set value = excluded.value, updated_at = now()"), {"name": name, "value": value})
    print(f"calibrated examples={len(rows)} dogs={len(ids)} match={best[1]} margin={best[2]} group={group} sorted_right={best[0]}", flush=True)


def run():
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            if not connection.execute(text("select 1 from information_schema.columns where table_name = 'faces' and column_name = 'box'")).first() or not connection.execute(text("select to_regclass('recognizer_settings')")).scalar():
                print("waiting for the app to update the database", flush=True)
                return
            settings = dict(connection.execute(text("select name, value from recognizer_settings")).all())
            match, margin, group = settings.get("match", MATCH), settings.get("margin", MARGIN), settings.get("group", GROUP)
            photos = connection.execute(text("select id, dog_id, web_key from dog_photos where indexed = false and upload_id is null order by id")).all()
        for photo in photos:
            started = time.perf_counter()
            vectors, boxes = dogs_in(photo.web_key)
            with engine.begin() as connection:
                if vectors:
                    connection.execute(text("insert into faces (photo_id, dog_id, score, confirmed, box, vector, created_at) values (:photo_id, :dog_id, 1, true, :box, :vector, now())"), {"photo_id": photo.id, "dog_id": photo.dog_id, "box": boxes[0], "vector": vectors[0].astype(np.float32).tobytes()})
                connection.execute(text("update dog_photos set indexed = true where id = :id"), {"id": photo.id})
            print(f"indexed photo={photo.id} dogs={len(vectors)} ms={(time.perf_counter() - started) * 1000:.0f}", flush=True)
        with engine.begin() as connection:
            uploads = connection.execute(text("select id, web_key from uploads where status = 'pending' order by id")).all()
        for upload in uploads:
            started = time.perf_counter()
            vectors, boxes = dogs_in(upload.web_key)
            with engine.begin() as connection:
                refs = refs_from(connection)
                unnamed = [(row.group_key, np.frombuffer(row.vector, dtype=np.float32)) for row in connection.execute(text("select group_key, vector from faces where dog_id is null and group_key > 0"))]
                matched = []
                for vector, box in zip(vectors, boxes):
                    dog_id, score, candidates = best_dog(vector, refs, match, margin)
                    group_key = None
                    if dog_id is None and not candidates:
                        sims = [(key, float(ref @ vector)) for key, ref in unnamed]
                        key, sim = max(sims, key=lambda item: item[1], default=(None, 0.0))
                        group_key = key if sim >= group else None
                    face_id = connection.execute(text("insert into faces (upload_id, dog_id, predicted_dog_id, group_key, candidates, score, box, vector, created_at) values (:upload_id, :dog_id, :dog_id, :group_key, :candidates, :score, :box, :vector, now()) returning id"), {"upload_id": upload.id, "dog_id": dog_id, "group_key": group_key, "candidates": candidates, "score": score, "box": box, "vector": vector.astype(np.float32).tobytes()}).scalar()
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
                connection.execute(text("update uploads set status = :status where id = :id"), {"status": "done" if vectors else "no_dog", "id": upload.id})
            print(f"sorted upload={upload.id} dogs={len(vectors)} matched={','.join(matched) or '-'} ms={(time.perf_counter() - started) * 1000:.0f}", flush=True)
        with engine.begin() as connection:
            refs = refs_from(connection)
            for face in connection.execute(text("select id, upload_id, vector, not_dogs, group_key from faces where dog_id is null and predicted_dog_id is null and upload_id is not null and (group_key > 0 or (group_key is null and cardinality(candidates) > 0))")).all():
                dog_id, score, candidates = best_dog(np.frombuffer(face.vector, dtype=np.float32), [ref for ref in refs if ref[0] not in face.not_dogs], match, margin)
                if dog_id is not None:
                    connection.execute(text("update faces set dog_id = :dog_id, predicted_dog_id = :dog_id, group_key = null, candidates = '{}', score = :score where id = :id"), {"dog_id": dog_id, "score": score, "id": face.id})
                    link(connection, face.upload_id, dog_id)
                    print(f"rematched face={face.id} dog={dog_id} score={score:.2f}", flush=True)
                else:
                    connection.execute(text("update faces set candidates = :candidates, group_key = :group_key, score = :score where id = :id"), {"candidates": candidates, "group_key": None if candidates else (face.group_key or face.id), "score": score, "id": face.id})
            calibrate(connection)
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
    finally:
        engine.dispose()
        lock.release()


@app.on_event("startup")
def startup():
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
