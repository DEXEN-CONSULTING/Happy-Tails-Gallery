import hashlib
import io
import json
import os
import re
import secrets
import sys
import threading
import zipfile
import urllib.error
import urllib.request
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

import numpy as np
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
from sqlalchemy import delete, func, inspect, select, text, update
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

sys.path.append(str(Path(__file__).resolve().parent.parent / "mcp"))

import board_core
from app import assistant, board_seed, storage
from app.db import Album, AlbumItem, AppSetting, Base, ChangeSet, Invite, LookAlike, Dog, DogMerge, Face, Person, PersonPhoto, PersonRef, Photo, PhotoDecision, RecognizerSetting, RolePermission, Section, SessionLocal, SyncDevice, Upload, UploadEvent, Visit, engine

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")
VARIANT_SIZES = {"web": 2048, "thumb": 720}
SIZES = ["Small", "Medium", "Large"]
ROLES = {"staff": "Volunteer or staff", "admin": "Admin", "owner": "Owner (main admin)"}
ACTIONS = {"check_in": "Check dogs in", "check_out": "Check dogs out"}
PIN_TRIES = 5
PIN_LOCK = timedelta(minutes=5)
INVITE_LIFE = timedelta(days=float(os.getenv("INVITE_DAYS", "7")))
SWIPE_BAND = float(os.getenv("SWIPE_BAND", "0.12"))
CONFLICT_GAP = float(os.getenv("CONFLICT_GAP", "0.08"))
STAY_FILTER = os.getenv("STAY_FILTER", "on") == "on"
STAY_MARGIN_DAYS = int(os.getenv("STAY_MARGIN_DAYS", "1"))
REFERENCE_MIN = int(os.getenv("REFERENCE_MIN", "4"))
GALLERY_GROUPS = {"none": "All together", "section": "By section", "date": "By arrival", "name": "By name"}
GALLERY_SHOWS = {"here": "Here now", "all": "Everyone", "away": "Not here"}
LOOSE_MATCHES = [20, 462, 464, 470, 472, 474, 476, 482, 483, 485, 487, 489, 491, 719, 831]
SYNC_MODES = {"keep": "Keep everything", "mirror": "Match the app", "upload": "Only upload"}
MANY_DOGS = int(os.environ.get("MANY_DOGS", "2"))
LIKE_PRIORITY_ROLES = [role.strip() for role in os.environ.get("LIKE_PRIORITY_ROLES", "owner,admin").split(",") if role.strip()]
SWIPE_PAIR_MIN = int(os.environ.get("SWIPE_PAIR_MIN", "10"))
STUDIO_TOKEN = os.environ.get("STUDIO_TOKEN", "")
CLAUDE_SHARE_PEOPLE = {name.strip().lower() for name in os.environ.get("CLAUDE_SHARE_PEOPLE", "").split(",") if name.strip()}
CLAUDE_LABEL_HEIGHT = 48
ROUND_GAP_SECONDS = float(os.environ.get("ROUND_GAP_SECONDS", "60"))
ROUND_MIN_PHOTOS = int(os.environ.get("ROUND_MIN_PHOTOS", "3"))
ROUND_JOIN_GAP = timedelta(minutes=float(os.environ.get("ROUND_JOIN_MINUTES", "10")))
ROUND_NAMED_MIN = int(os.environ.get("ROUND_NAMED_MIN", "2"))
ROUND_LOOSE_PHOTOS = int(os.environ.get("ROUND_LOOSE_PHOTOS", "10"))
ROUND_MARGIN = float(os.environ.get("ROUND_MARGIN", "0.1"))
ROUND_DOGS = int(os.environ.get("ROUND_DOGS", "4"))
ROUNDS_SHOWN = int(os.environ.get("ROUNDS_SHOWN", "60"))
REFERENCE_WEIGHT = float(os.environ.get("REFERENCE_WEIGHT", "0.7"))
TIE_GAP = float(os.environ.get("TIE_GAP", "0.05"))
PHOTOS_PER_PAGE = int(os.environ.get("PHOTOS_PER_PAGE", "240"))
EXCLUDE_REASONS = {"twin": "Same photo saved under two dogs", "stray": "Looks more like another dog", "by_hand": "Taken out by hand", "background": "Not a main dog in the photo", "skipped": "Skipped in the swipe"}
MAMBA_MAUI = {"mamba": 16, "maui": 40, "mamba_others": [2642, 2653, 2693, 2743], "maui_others": [3037], "maui_groups": [2371, 2372, 2373, 2376, 2377], "maui_copies": [3080, 3083, 3096, 3099]}
ARCHIVE_REASONS = {"blurry": "Out of focus", "duplicate": "Look-alikes", "no_dog": "No dog or person", "hard": "Hard to tell", "by_hand": "Archived by hand", "bad": "Deleted from the swipe"}
LOCAL_TZ = ZoneInfo(os.getenv("TIME_ZONE", "America/Toronto"))
RECOGNIZER_URL = os.getenv("RECOGNIZER_URL", "").rstrip("/")
PHOTO_DATE_WINDOW = timedelta(days=30 * float(os.getenv("PHOTO_DATE_MAX_AGE_MONTHS", "2")))
ASSET_VERSION = hashlib.sha1(b"".join(path.read_bytes() for path in sorted(STATIC_DIR.iterdir()))).hexdigest()[:10]

board_core.CONNECT = engine.connect
Base.metadata.create_all(engine)
with engine.begin() as connection:
    photo_columns = {column["name"] for column in inspect(connection).get_columns("dog_photos")}
    if "taken_at" not in photo_columns:
        connection.execute(text("ALTER TABLE dog_photos ADD COLUMN taken_at TIMESTAMP WITH TIME ZONE"))
    if "upload_id" not in photo_columns:
        connection.execute(text("ALTER TABLE dog_photos ADD COLUMN upload_id INTEGER REFERENCES uploads(id) ON DELETE SET NULL"))
    if "indexed" not in photo_columns:
        connection.execute(text("ALTER TABLE dog_photos ADD COLUMN indexed BOOLEAN NOT NULL DEFAULT false"))
    for table in ("uploads", "dog_photos"):
        if "camera_taken_at" not in {column["name"] for column in inspect(connection).get_columns(table)}:
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN camera_taken_at TIMESTAMP WITH TIME ZONE"))
            connection.execute(text(f"UPDATE {table} SET camera_taken_at = taken_at"))
            connection.execute(text(f"UPDATE {table} SET taken_at = NULL WHERE taken_at < created_at - :window OR taken_at > created_at + interval '1 day'"), {"window": PHOTO_DATE_WINDOW})
    for table in ("uploads", "dog_photos"):
        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS people SMALLINT"))
    connection.execute(text("ALTER TABLE uploads ADD COLUMN IF NOT EXISTS people_scanned_at TIMESTAMP WITH TIME ZONE"))
    connection.execute(text("ALTER TABLE albums ADD COLUMN IF NOT EXISTS reveal_until DATE"))
    connection.execute(text("ALTER TABLE dog_photos ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP WITH TIME ZONE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS cover_key VARCHAR(300) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS cover_crop VARCHAR(80) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE person_photos ADD COLUMN IF NOT EXISTS method VARCHAR(10) NOT NULL DEFAULT 'face'"))
    for column in ("reference", "pinned", "skip_reference"):
        connection.execute(text(f"ALTER TABLE faces ADD COLUMN IF NOT EXISTS {column} BOOLEAN NOT NULL DEFAULT false"))
    for table in ("uploads", "dog_photos"):
        for column in ("liked", "public"):
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} BOOLEAN NOT NULL DEFAULT false"))
    fresh_likes = not connection.execute(text("SELECT to_regclass('photo_likes')")).scalar()
    connection.execute(text("CREATE TABLE IF NOT EXISTS photo_likes (id SERIAL PRIMARY KEY, upload_id INTEGER, photo_id INTEGER, person VARCHAR(120) NOT NULL, role VARCHAR(20) NOT NULL DEFAULT '', created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now())"))
    connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_photo_likes ON photo_likes (coalesce(upload_id, 0), coalesce(photo_id, 0), person)"))
    if fresh_likes:
        connection.execute(text("INSERT INTO photo_likes (upload_id, person, role) SELECT id, 'Earlier likes', 'owner' FROM uploads WHERE liked"))
        connection.execute(text("INSERT INTO photo_likes (photo_id, person, role) SELECT id, 'Earlier likes', 'owner' FROM dog_photos WHERE liked AND upload_id IS NULL"))
    for column in ("sharpness REAL", "look BYTEA", "archived_at TIMESTAMP WITH TIME ZONE", "archive_reason VARCHAR(20) NOT NULL DEFAULT ''", "keep_id INTEGER", "tidied_at TIMESTAMP WITH TIME ZONE", "clip BYTEA", "appeal REAL", "clip_scores TEXT"):
        connection.execute(text(f"ALTER TABLE uploads ADD COLUMN IF NOT EXISTS {column}"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_uploads_archived_at ON uploads (archived_at)"))
    for column in ("old_import BOOLEAN NOT NULL DEFAULT false", "photo_date TIMESTAMP WITH TIME ZONE", "date_source VARCHAR(20) NOT NULL DEFAULT ''"):
        connection.execute(text(f"ALTER TABLE uploads ADD COLUMN IF NOT EXISTS {column}"))
    for column in ("background BOOLEAN", "background_by VARCHAR(120) NOT NULL DEFAULT ''", "background_score REAL"):
        connection.execute(text(f"ALTER TABLE uploads ADD COLUMN IF NOT EXISTS {column}"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_uploads_background ON uploads (background)"))
    for column in ("fix_checked_at TIMESTAMP WITH TIME ZONE", "fixed_at TIMESTAMP WITH TIME ZONE", "fix_detail TEXT NOT NULL DEFAULT ''", "plain_web_key VARCHAR(300) NOT NULL DEFAULT ''", "plain_thumb_key VARCHAR(300) NOT NULL DEFAULT ''"):
        connection.execute(text(f"ALTER TABLE uploads ADD COLUMN IF NOT EXISTS {column}"))
    for column in ("quality_hidden_at TIMESTAMP WITH TIME ZONE", "quality_reason VARCHAR(20) NOT NULL DEFAULT ''", "quality_checked_at TIMESTAMP WITH TIME ZONE", "dog_focus REAL", "dog_share REAL", "dog_area REAL"):
        connection.execute(text(f"ALTER TABLE dog_photos ADD COLUMN IF NOT EXISTS {column}"))
    connection.execute(text("ALTER TABLE faces ADD COLUMN IF NOT EXISTS excluded VARCHAR(20) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE people ADD COLUMN IF NOT EXISTS faces_on BOOLEAN NOT NULL DEFAULT false"))
    connection.execute(text("ALTER TABLE people ADD COLUMN IF NOT EXISTS email VARCHAR(200) UNIQUE"))
    connection.execute(text("ALTER TABLE people ADD COLUMN IF NOT EXISTS password_hash VARCHAR(200) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE people ADD COLUMN IF NOT EXISTS faces_on_at TIMESTAMP WITH TIME ZONE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS board_zone VARCHAR(80) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS flags VARCHAR(80) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS feed_note TEXT NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS eats_last BOOLEAN NOT NULL DEFAULT false"))
    connection.execute(text("ALTER TABLE board_tasks ADD COLUMN IF NOT EXISTS assignee VARCHAR(120) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS arrival_spot VARCHAR(80) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS feeding_text TEXT NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS board_order INTEGER NOT NULL DEFAULT 0"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS arrival_was DATE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS departure_was DATE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS flag_notes TEXT NOT NULL DEFAULT ''"))
    board_core.ensure_zone(connection, "Lisa's")
    for found in board_core.rows(connection, "SELECT DISTINCT dogs.id FROM dogs JOIN feed_items ON feed_items.dog_id = dogs.id WHERE dogs.feeding_text = ''"):
        connection.execute(text("UPDATE dogs SET feeding_text = :text WHERE id = :id"), {"text": board_core.sheet_text(board_core.sheet(connection, found["id"])), "id": found["id"]})
    connection.execute(text("ALTER TABLE board_tasks ADD COLUMN IF NOT EXISTS done_at TIMESTAMP WITH TIME ZONE"))
    connection.execute(text("ALTER TABLE board_tasks ADD COLUMN IF NOT EXISTS planned_at TIME"))
    connection.execute(text("ALTER TABLE board_tasks ADD COLUMN IF NOT EXISTS repeat VARCHAR(4) NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE board_tasks ADD COLUMN IF NOT EXISTS round_day DATE"))
    connection.execute(text("ALTER TABLE board_tasks ADD COLUMN IF NOT EXISTS round_meal VARCHAR(2)"))
    connection.execute(text("INSERT INTO board_task_done (task_id, title, assignee, done_at) SELECT id, title, assignee, done_at FROM board_tasks WHERE done_at IS NOT NULL ON CONFLICT DO NOTHING"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS arrival_time TIME"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS departure_time TIME"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS arrived_at TIMESTAMP WITH TIME ZONE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS left_at TIMESTAMP WITH TIME ZONE"))
    if "present" not in {column["name"] for column in inspect(connection).get_columns("dogs")}:
        connection.execute(text("ALTER TABLE dogs ADD COLUMN present BOOLEAN NOT NULL DEFAULT true"))
    if "box" not in {column["name"] for column in inspect(connection).get_columns("faces")}:
        connection.execute(text("ALTER TABLE faces ADD COLUMN IF NOT EXISTS box REAL[]"))
    if "review" not in {column["name"] for column in inspect(connection).get_columns("faces")}:
        connection.execute(text("ALTER TABLE faces ADD COLUMN IF NOT EXISTS candidates INTEGER[] NOT NULL DEFAULT '{}'"))
        connection.execute(text("ALTER TABLE faces ADD COLUMN IF NOT EXISTS review BOOLEAN NOT NULL DEFAULT false"))
    if "not_dogs" not in {column["name"] for column in inspect(connection).get_columns("faces")}:
        connection.execute(text("ALTER TABLE faces ADD COLUMN IF NOT EXISTS checked_at TIMESTAMP WITH TIME ZONE"))
        connection.execute(text("ALTER TABLE faces ADD COLUMN IF NOT EXISTS not_dogs INTEGER[] NOT NULL DEFAULT '{}'"))
    if "confirmed" not in {column["name"] for column in inspect(connection).get_columns("faces")}:
        connection.execute(text("ALTER TABLE faces ADD COLUMN predicted_dog_id INTEGER REFERENCES dogs(id) ON DELETE SET NULL"))
        connection.execute(text("ALTER TABLE faces ADD COLUMN confirmed BOOLEAN NOT NULL DEFAULT false"))
        connection.execute(text("UPDATE faces SET confirmed = true WHERE photo_id IS NOT NULL AND dog_id IS NOT NULL"))
        connection.execute(text("UPDATE faces SET predicted_dog_id = dog_id WHERE upload_id IS NOT NULL AND dog_id IS NOT NULL AND score >= 0.72"))
        connection.execute(text("UPDATE faces SET confirmed = true WHERE upload_id IS NOT NULL AND dog_id IS NOT NULL AND predicted_dog_id IS NULL"))
board_seed.seed(engine)
board_seed.seed_times(engine)
board_seed.merge_zones(engine)
board_seed.board_spots_only(engine)
board_seed.rename_ilsa(engine)
with SessionLocal() as db:
    known = set(db.scalars(select(Section.name)))
    position = db.scalar(select(func.max(Section.position))) or 0
    for name in db.scalars(select(Dog.section).where(Dog.section != "").distinct().order_by(Dog.section)):
        if name not in known:
            position += 1
            db.add(Section(name=name, position=position))
    db.commit()

app = FastAPI(title="Happy Tails")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SECRET_KEY") or secrets.token_urlsafe(32),
    https_only=bool(os.getenv("RAILWAY_ENVIRONMENT")),
    max_age=60 * 60 * 24 * 60,
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals["photo_url"] = storage.url
templates.env.globals["small_url"] = storage.small_url
templates.env.globals["asset_version"] = ASSET_VERSION


def photo_age(moment: datetime):
    local = moment.astimezone(LOCAL_TZ)
    days = (datetime.now(LOCAL_TZ).date() - local.date()).days
    relative = "Today" if days <= 0 else "Yesterday" if days == 1 else f"{days} days ago" if days < 30 else local.strftime("%b %-d, %Y")
    return relative if days >= 30 else f"{relative} · {local.strftime('%b %-d')}"


templates.env.filters["age"] = photo_age


def by_day(photos):
    today = datetime.now(LOCAL_TZ).date()
    days = {}
    for photo in photos:
        day = photo.when.astimezone(LOCAL_TZ).date()
        days.setdefault(day, []).append(photo)
    return [("Today" if day == today else "Yesterday" if (today - day).days == 1 else day.strftime("%A, %b %-d" if day.year == today.year else "%A, %b %-d, %Y"), items) for day, items in sorted(days.items(), reverse=True)]


templates.env.filters["by_day"] = by_day
def stay_range(arrival, departure):
    start, end = [date.fromisoformat(value) if isinstance(value, str) else value for value in (arrival, departure)]
    label = lambda day: day.strftime("%b %-d")
    if start and end and start == end:
        return label(start)
    if start and end:
        return f"{label(start)} – {end.day if (start.year, start.month) == (end.year, end.month) else label(end)}"
    return f"{label(start)} –" if start else f"– {label(end)}" if end else ""


templates.env.filters["board_date"] = lambda value: (date.fromisoformat(value) if isinstance(value, str) else value).strftime("%a %b %-d")
templates.env.globals["stay_range"] = stay_range
templates.env.filters["board_time"] = lambda value: datetime.fromisoformat(value).astimezone(LOCAL_TZ).strftime("%-I:%M %p")
templates.env.filters["board_time_any"] = lambda value: value.astimezone(LOCAL_TZ).strftime("%-I:%M:%S %p")
templates.env.filters["board_time_any_day"] = lambda value: value.astimezone(LOCAL_TZ).strftime("%b %-d at %-I:%M %p")
templates.env.filters["day_label"] = lambda photo: by_day([photo])[0][0]


@app.on_event("startup")
def backfill_upload_log():
    with SessionLocal() as db:
        since = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = db.scalars(select(Upload).where(Upload.created_at >= since, ~select(UploadEvent.id).where(UploadEvent.upload_id == Upload.id).exists()).order_by(Upload.id)).all()
        for upload in rows:
            db.add(UploadEvent(batch=f"{since:%Y-%m-%d} before the upload log", upload_id=upload.id, filename=upload.filename, event="saved", detail=f"{upload.width}x{upload.height}, {upload.size_bytes // 1024} KB, taken {upload.camera_taken_at.astimezone(LOCAL_TZ):%b %d %H:%M}" if upload.camera_taken_at else "no camera date", created_at=upload.created_at))
        db.commit()
        print(f"upload log backfilled today={len(rows)}", flush=True)
        for upload in db.scalars(select(Upload).where(Upload.created_at >= since).order_by(Upload.id)):
            print(f"today upload={upload.id} file={upload.filename!r} at={upload.created_at.astimezone(LOCAL_TZ):%H:%M:%S} taken={upload.camera_taken_at.astimezone(LOCAL_TZ).strftime('%b %d %H:%M:%S') if upload.camera_taken_at else '-'} status={upload.status} archived={upload.archive_reason or '-'}", flush=True)


@app.on_event("startup")
def wake_recognizer():
    start_recognizer()


@app.on_event("startup")
def make_small_photos():
    threading.Thread(target=storage.fill_minis, daemon=True).start()


@app.middleware("http")
async def cache_static(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = storage.CACHE_CONTROL
    return response


def get_db():
    with SessionLocal() as db:
        yield db


def require_admin(request: Request):
    if not request.session.get("admin"):
        raise HTTPException(status_code=303 if not request.session.get("staff") else 403, headers={"Location": "/login"})


def require_staff(request: Request):
    if not request.session.get("admin") and not request.session.get("staff"):
        raise HTTPException(status_code=303, headers={"Location": "/login"})


def claude_share(request: Request):
    if not CLAUDE_SHARE_PEOPLE or not request.session.get("person_id") or request.url.path.startswith(("/a/", "/p/")):
        return False
    with SessionLocal() as db:
        person = db.get(Person, request.session["person_id"])
        return bool(person and person.active and person.name.lower() in CLAUDE_SHARE_PEOPLE)


def require_claude_share(request: Request):
    if not claude_share(request):
        raise HTTPException(status_code=404)


templates.env.globals["claude_share"] = claude_share


def setting(name: str, db: Session, default: str = ""):
    row = db.get(AppSetting, name)
    return row.value if row else default


def require_viewer(request: Request, db: Session = Depends(get_db)):
    if request.session.get("admin") or request.session.get("staff"):
        return
    guest = request.session.get("guest", "")
    if not guest or guest != setting("guest_token", db):
        request.session.clear()
        raise HTTPException(status_code=303, headers={"Location": "/login"})


def hash_pin(pin: str):
    salt = secrets.token_hex(16)
    return f"{salt}${hashlib.pbkdf2_hmac('sha256', pin.encode(), bytes.fromhex(salt), 200_000).hex()}"


def check_pin(pin: str, stored: str):
    if "$" not in stored:
        return False
    salt, digest = stored.split("$", 1)
    return secrets.compare_digest(hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex(), digest)


def permissions(request: Request, db: Session, role: str = ""):
    if not role and request.session.get("guest"):
        return {action: False for action in ACTIONS}
    role = role or ("admin" if request.session.get("admin") else "staff")
    saved = {row.action: row.allowed for row in db.scalars(select(RolePermission).where(RolePermission.role == role))}
    return {action: role in ("admin", "owner") or saved.get(action, True) for action in ACTIONS}


def get_dog(dog_id: int, db: Session):
    dog = db.get(Dog, dog_id)
    if not dog:
        raise HTTPException(status_code=404)
    return dog


def get_photo(photo_id: int, db: Session):
    photo = db.get(Photo, photo_id)
    if not photo:
        raise HTTPException(status_code=404)
    return photo


def section_names(db: Session):
    return list(db.scalars(select(Section.name).order_by(Section.position, Section.id)))


def get_section(section_id: int, db: Session):
    section = db.get(Section, section_id)
    if not section:
        raise HTTPException(status_code=404)
    return section


def start_recognizer():
    if RECOGNIZER_URL:
        threading.Thread(target=call_recognizer, daemon=True).start()


def call_recognizer():
    for attempt in range(1, 11):
        try:
            urllib.request.urlopen(urllib.request.Request(f"{RECOGNIZER_URL}/process", method="POST"), timeout=180).read()
            return
        except Exception as error:
            print(f"recognizer call failed attempt={attempt} {error}", flush=True)
            threading.Event().wait(min(30, 5 * attempt))


def remove_photo(photo: Photo, db: Session):
    if photo.liked or photo.public:
        return
    keys = [photo.original_key, photo.web_key, photo.thumb_key]
    upload_id = photo.upload_id
    db.execute(update(Face).where(Face.photo_id == photo.id).values(photo_id=None))
    if upload_id:
        db.execute(update(Face).where(Face.upload_id == upload_id, Face.dog_id == photo.dog_id).values(dog_id=None, group_key=-1))
    db.delete(photo)
    db.flush()
    if db.scalar(select(func.count(Photo.id)).where(Photo.original_key == photo.original_key)):
        return
    if upload_id:
        upload = db.get(Upload, upload_id)
        if upload:
            db.delete(upload)
    storage.delete(keys)


def link_photo(upload: Upload, dog_id: int, db: Session):
    if db.scalar(select(Photo.id).where(Photo.upload_id == upload.id, Photo.dog_id == dog_id)):
        return
    db.add(Photo(
        dog_id=dog_id,
        upload_id=upload.id,
        filename=upload.filename,
        content_type=upload.content_type,
        original_key=upload.original_key,
        web_key=upload.web_key,
        thumb_key=upload.thumb_key,
        width=upload.width,
        height=upload.height,
        size_bytes=upload.size_bytes,
        taken_at=upload.taken_at,
        camera_taken_at=upload.camera_taken_at,
        indexed=True,
    ))


def set_aside(upload: Upload, keep: bool, db: Session):
    if db.scalar(select(Photo.id).where(Photo.upload_id == upload.id)):
        return
    if keep or upload.liked or upload.public:
        upload.status = "kept"
        return
    storage.delete([key for key in (upload.original_key, upload.web_key, upload.thumb_key, upload.plain_web_key, upload.plain_thumb_key) if key])
    db.delete(upload)


def unnamed_groups(db: Session):
    faces = db.scalars(select(Face).join(Upload, Upload.id == Face.upload_id).where(Face.dog_id.is_(None), Face.group_key > 0, Upload.archived_at.is_(None)).order_by(Face.group_key, Face.id)).all()
    groups = {}
    for face in faces:
        groups.setdefault(face.group_key, {})[face.upload_id] = face.upload
    return sorted(groups.items(), key=lambda item: -len(item[1]))


def taken_at(image: Image.Image):
    value = image.getexif().get_ifd(0x8769).get(0x9003) or image.getexif().get(0x0132)
    try:
        return datetime.strptime(str(value).strip(), "%Y:%m:%d %H:%M:%S").replace(tzinfo=LOCAL_TZ) if value else None
    except ValueError:
        return None


def trusted_date(camera: datetime | None):
    now = datetime.now(UTC)
    return camera if camera and now - PHOTO_DATE_WINDOW <= camera <= now + timedelta(days=1) else None


def render_variants(data: bytes):
    original = Image.open(io.BytesIO(data))
    image = ImageOps.exif_transpose(original)
    rgb = image.convert("RGB")
    variants = {}
    for name, size in VARIANT_SIZES.items():
        resized = rgb.copy()
        resized.thumbnail((size, size), Image.LANCZOS)
        buffer = io.BytesIO()
        resized.save(buffer, "JPEG", quality=85, optimize=True, progressive=True)
        variants[name] = buffer.getvalue()
    return image.width, image.height, variants, taken_at(original)


def add_photo(dog: Dog, data: bytes, filename: str, content_type: str, db: Session):
    try:
        width, height, variants, taken = render_variants(data)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
        raise HTTPException(status_code=400, detail=f"{filename} is not a photo we can read")
    stem = uuid4().hex
    extension = Path(filename).suffix.lower() or ".jpg"
    photo = Photo(
        dog=dog,
        filename=Path(filename).name,
        content_type=content_type,
        original_key=f"originals/{dog.id}/{stem}{extension}",
        web_key=f"web/{dog.id}/{stem}.jpg",
        thumb_key=f"thumbs/{dog.id}/{stem}.jpg",
        width=width,
        height=height,
        size_bytes=len(data),
        taken_at=trusted_date(taken),
        camera_taken_at=taken,
    )
    storage.put(photo.original_key, data, content_type)
    storage.put(photo.web_key, variants["web"], "image/jpeg")
    storage.put(photo.thumb_key, variants["thumb"], "image/jpeg")
    db.add(photo)
    db.commit()
    return photo


def parse_date(value: str):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def share_links(request: Request, dog: Dog):
    link = f"{PUBLIC_URL or str(request.base_url).rstrip('/')}/p/{dog.share_token}"
    greeting = f"Hi {dog.owner_name.split()[0]}!" if dog.owner_name else "Hi!"
    message = f"{greeting} Here are the latest photos of {dog.name} at Happy Tails: {link}"
    phone = re.sub(r"\D", "", dog.owner_phone)
    return {
        "link": link,
        "whatsapp": f"https://wa.me/{phone}?text={quote(message)}" if phone else "",
        "email": f"mailto:{dog.owner_email}?subject={quote(f'Photos of {dog.name} at Happy Tails')}&body={quote(message)}" if dog.owner_email else "",
    }


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    people = db.scalars(select(Person).where(Person.active.is_(True), Person.pin_hash != "").order_by(Person.name)).all()
    return templates.TemplateResponse(request, "login.html", {"error": False, "people": people, "guest_on": bool(setting("guest_token", db))})


@app.post("/login/guest")
def login_guest(request: Request, db: Session = Depends(get_db)):
    current = setting("guest_token", db)
    if not current:
        return RedirectResponse("/login", status_code=303)
    request.session.clear()
    request.session["guest"] = current
    request.session["person"] = "Guest"
    request.session["contact"] = setting("invite_contact", db, "Arturo")
    return RedirectResponse("/", status_code=303)


@app.post("/login")
def login(request: Request, password: str = Form(...), db: Session = Depends(get_db)):
    if ADMIN_PASSWORD and secrets.compare_digest(password, ADMIN_PASSWORD):
        request.session.clear()
        request.session["admin"] = True
        request.session["person"] = "Owner"
        return RedirectResponse("/", status_code=303)
    people = db.scalars(select(Person).where(Person.active.is_(True), Person.pin_hash != "").order_by(Person.name)).all()
    return templates.TemplateResponse(request, "login.html", {"error": True, "people": people, "guest_on": bool(setting("guest_token", db))}, status_code=401)


@app.post("/login/email")
def email_login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    person = db.scalar(select(Person).where(func.lower(Person.email) == email.strip().lower(), Person.active.is_(True), Person.role.in_(("admin", "owner"))))
    now = datetime.now(UTC)
    locked = person and person.locked_until and person.locked_until.replace(tzinfo=person.locked_until.tzinfo or UTC) > now
    if person and not locked and check_pin(password, person.password_hash):
        person.failed_attempts = 0
        person.locked_until = None
        db.commit()
        request.session.clear()
        request.session["admin"] = True
        request.session["person"] = person.name
        request.session["person_id"] = person.id
        request.session["role"] = person.role
        return RedirectResponse("/", status_code=303)
    if person and not locked:
        person.failed_attempts += 1
        if person.failed_attempts >= PIN_TRIES:
            person.failed_attempts = 0
            person.locked_until = now + PIN_LOCK
        db.commit()
    people = db.scalars(select(Person).where(Person.active.is_(True), Person.pin_hash != "").order_by(Person.name)).all()
    return templates.TemplateResponse(request, "login.html", {"email_error": True, "people": people, "guest_on": bool(setting("guest_token", db))}, status_code=401)


@app.get("/login/{person_id}")
def pin_form(request: Request, person_id: int, db: Session = Depends(get_db)):
    person = db.get(Person, person_id)
    if not person or not person.active:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(request, "pin.html", {"person": person, "error": ""})


@app.post("/login/{person_id}")
def pin_login(request: Request, person_id: int, pin: str = Form(...), db: Session = Depends(get_db)):
    person = db.get(Person, person_id)
    if not person or not person.active:
        return RedirectResponse("/login", status_code=303)
    now = datetime.now(UTC)
    locked = person.locked_until and person.locked_until.replace(tzinfo=person.locked_until.tzinfo or UTC) > now
    if not locked and check_pin(pin, person.pin_hash):
        person.failed_attempts = 0
        person.locked_until = None
        db.commit()
        request.session.clear()
        request.session["admin" if person.role in ("admin", "owner") else "staff"] = True
        request.session["person"] = person.name
        request.session["person_id"] = person.id
        request.session["role"] = person.role
        return RedirectResponse("/", status_code=303)
    if not locked:
        person.failed_attempts += 1
        if person.failed_attempts >= PIN_TRIES:
            person.failed_attempts = 0
            person.locked_until = now + PIN_LOCK
            locked = True
        db.commit()
    error = "Too many tries. Wait 5 minutes and try again." if locked else "That PIN didn't work. Please try again."
    return templates.TemplateResponse(request, "pin.html", {"person": person, "error": error}, status_code=401)


@app.get("/people", dependencies=[Depends(require_admin)])
def people_page(request: Request, error: str = "", saved: str = "", db: Session = Depends(get_db)):
    people = db.scalars(select(Person).order_by(Person.active.desc(), Person.name)).all()
    base = PUBLIC_URL or str(request.base_url).rstrip("/")
    guest_token = setting("guest_token", db)
    invites = db.scalars(select(Invite).where(Invite.used_at.is_(None), Invite.expires_at > datetime.now(UTC)).order_by(Invite.created_at.desc())).all()
    return templates.TemplateResponse(request, "people.html", {
        "people": people, "roles": ROLES, "actions": ACTIONS, "staff": permissions(request, db, "staff"), "error": error, "saved": saved,
        "guest_link": f"{base}/guest/{guest_token}" if guest_token else "", "contact": setting("invite_contact", db, "Arturo"),
        "invites": [(invite, f"{base}/join/{invite.token}") for invite in invites],
        "invite_days": round(INVITE_LIFE.total_seconds() / 86400),
    })


@app.post("/people/guest", dependencies=[Depends(require_admin)])
def update_guest(action: str = Form(...), contact: str = Form(""), db: Session = Depends(get_db)):
    if action == "contact":
        row = db.get(AppSetting, "invite_contact") or AppSetting(name="invite_contact")
        row.value = contact.strip()[:120] or "Arturo"
        db.add(row)
    else:
        row = db.get(AppSetting, "guest_token") or AppSetting(name="guest_token")
        row.value = secrets.token_urlsafe(18) if action == "new" else ""
        db.add(row)
    db.commit()
    return RedirectResponse("/people#guest", status_code=303)


@app.post("/people/invites", dependencies=[Depends(require_admin)])
def create_invite(request: Request, db: Session = Depends(get_db)):
    db.add(Invite(token=secrets.token_urlsafe(18), created_by=request.session.get("person", ""), expires_at=datetime.now(UTC) + INVITE_LIFE))
    db.commit()
    return RedirectResponse("/people#invites", status_code=303)


@app.post("/people/invites/{invite_id}/delete", dependencies=[Depends(require_admin)])
def delete_invite(invite_id: int, db: Session = Depends(get_db)):
    invite = db.get(Invite, invite_id)
    if invite and not invite.used_at:
        db.delete(invite)
        db.commit()
    return RedirectResponse("/people#invites", status_code=303)


@app.get("/guest/{token}")
def guest_pass(request: Request, token: str, db: Session = Depends(get_db)):
    current = setting("guest_token", db)
    if not current or not secrets.compare_digest(token, current):
        return templates.TemplateResponse(request, "link_closed.html", {"what": "guest pass"}, status_code=404)
    request.session.clear()
    request.session["guest"] = current
    request.session["person"] = "Guest"
    request.session["contact"] = setting("invite_contact", db, "Arturo")
    return RedirectResponse("/", status_code=303)


def open_invite(token: str, db: Session):
    invite = db.scalar(select(Invite).where(Invite.token == token))
    return invite if invite and not invite.used_at and invite.expires_at.replace(tzinfo=invite.expires_at.tzinfo or UTC) > datetime.now(UTC) else None


@app.get("/join/{token}")
def join_form(request: Request, token: str, db: Session = Depends(get_db)):
    if not open_invite(token, db):
        return templates.TemplateResponse(request, "link_closed.html", {"what": "invitation"}, status_code=404)
    return templates.TemplateResponse(request, "join.html", {"error": "", "name": ""})


@app.post("/join/{token}")
def join(request: Request, token: str, name: str = Form(...), pin: str = Form(...), pin_again: str = Form(...), db: Session = Depends(get_db)):
    invite = open_invite(token, db)
    if not invite:
        return templates.TemplateResponse(request, "link_closed.html", {"what": "invitation"}, status_code=404)
    name = name.strip()[:120]
    error = "Please write your name." if not name else "The PIN has to be exactly 4 numbers." if not re.fullmatch(r"\d{4}", pin) else "The two PINs don't match." if pin != pin_again else "Someone with that name is already on the list. Try adding your last name." if db.scalar(select(Person.id).where(func.lower(Person.name) == name.lower())) else ""
    if error:
        return templates.TemplateResponse(request, "join.html", {"error": error, "name": name}, status_code=400)
    person = Person(name=name, role="staff", pin_hash=hash_pin(pin))
    db.add(person)
    invite.used_at = datetime.now(UTC)
    invite.used_by = name
    db.commit()
    request.session.clear()
    request.session["staff"] = True
    request.session["person"] = name
    request.session["person_id"] = person.id
    return RedirectResponse("/", status_code=303)


@app.post("/people/permissions", dependencies=[Depends(require_admin)])
def update_permissions(allowed: list[str] = Form([]), db: Session = Depends(get_db)):
    for action in ACTIONS:
        row = db.get(RolePermission, ("staff", action)) or RolePermission(role="staff", action=action)
        row.allowed = action in allowed
        db.add(row)
    db.commit()
    return RedirectResponse("/people?saved=1", status_code=303)


@app.post("/people", dependencies=[Depends(require_admin)])
def create_person(name: str = Form(...), role: str = Form("staff"), pin: str = Form(...), db: Session = Depends(get_db)):
    name = name.strip()[:120]
    if not re.fullmatch(r"\d{4}", pin):
        return RedirectResponse("/people?error=pin", status_code=303)
    if not name or db.scalar(select(Person.id).where(func.lower(Person.name) == name.lower())):
        return RedirectResponse("/people?error=exists", status_code=303)
    db.add(Person(name=name, role=role if role in ROLES else "staff", pin_hash=hash_pin(pin)))
    db.commit()
    return RedirectResponse("/people", status_code=303)


@app.post("/people/{person_id}", dependencies=[Depends(require_admin)])
def update_person(person_id: int, role: str = Form("staff"), pin: str = Form(""), active: str = Form(""), db: Session = Depends(get_db)):
    person = db.get(Person, person_id)
    if not person:
        raise HTTPException(status_code=404)
    if pin and not re.fullmatch(r"\d{4}", pin):
        return RedirectResponse("/people?error=pin", status_code=303)
    person.role = role if role in ROLES else "staff"
    person.active = active == "on"
    if not person.active:
        forget_face(person, db)
    if pin:
        person.pin_hash = hash_pin(pin)
        person.failed_attempts = 0
        person.locked_until = None
    db.commit()
    return RedirectResponse("/people", status_code=303)


def signed_in_person(request: Request, db: Session):
    person = db.get(Person, request.session.get("person_id") or 0) or db.scalar(select(Person).where(Person.name == request.session.get("person", "")))
    return person if person and person.active else None


def forget_face(person: Person, db: Session):
    storage.delete([ref.image_key for ref in person.refs])
    person.refs.clear()
    db.execute(delete(PersonPhoto).where(PersonPhoto.person_id == person.id))
    person.faces_on = False
    person.faces_on_at = None


def photos_of(person: Person, db: Session):
    return db.scalars(select(Upload).join(PersonPhoto, PersonPhoto.upload_id == Upload.id).where(PersonPhoto.person_id == person.id, PersonPhoto.hidden.is_(False)).order_by(func.coalesce(Upload.taken_at, Upload.created_at).desc())).all()


@app.get("/me", dependencies=[Depends(require_staff)])
def my_profile(request: Request, db: Session = Depends(get_db)):
    person = signed_in_person(request, db)
    photos = photos_of(person, db) if person and person.faces_on else []
    refs = person.refs if person else []
    return templates.TemplateResponse(request, "me.html", {"person": person, "photos": photos, "ready": sum(ref.found is True for ref in refs), "waiting": sum(ref.found is None for ref in refs), "no_face": sum(ref.found is False for ref in refs)})


@app.post("/me/email", dependencies=[Depends(require_admin)])
def set_email_login(request: Request, email: str = Form(...), password: str = Form(""), again: str = Form(""), db: Session = Depends(get_db)):
    person = signed_in_person(request, db)
    email = email.strip().lower()
    if not person or person.role not in ("admin", "owner"):
        return RedirectResponse("/me?email=admin", status_code=303)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or db.scalar(select(Person.id).where(func.lower(Person.email) == email, Person.id != person.id)):
        return RedirectResponse("/me?email=taken", status_code=303)
    if (password or not person.password_hash) and (len(password) < 10 or password != again):
        return RedirectResponse("/me?email=password", status_code=303)
    person.email = email
    if password:
        person.password_hash = hash_pin(password)
    db.commit()
    return RedirectResponse("/me?email=saved", status_code=303)


@app.post("/me/faces", dependencies=[Depends(require_staff)])
def turn_on_faces(request: Request, files: list[UploadFile], agree: str = Form(""), db: Session = Depends(get_db)):
    person = signed_in_person(request, db)
    if not person:
        return RedirectResponse("/me", status_code=303)
    if agree != "on" and not person.faces_on:
        return RedirectResponse("/me?error=agree", status_code=303)
    failed = [ref for ref in person.refs if ref.found is False]
    storage.delete([ref.image_key for ref in failed])
    for ref in failed:
        person.refs.remove(ref)
    for upload_file in [item for item in files if item.filename][:3]:
        try:
            _, _, variants, _ = render_variants(upload_file.file.read())
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
            return RedirectResponse("/me?error=photo", status_code=303)
        key = f"people/{person.id}/{uuid4().hex}.jpg"
        storage.put(key, variants["web"], "image/jpeg")
        person.refs.append(PersonRef(image_key=key))
    if not person.refs:
        return RedirectResponse("/me?error=photo", status_code=303)
    if not person.faces_on:
        person.faces_on = True
        person.faces_on_at = datetime.now(UTC)
    db.commit()
    start_recognizer()
    return RedirectResponse("/me?on=1", status_code=303)


@app.post("/me/faces/off", dependencies=[Depends(require_staff)])
def turn_off_faces(request: Request, db: Session = Depends(get_db)):
    person = signed_in_person(request, db)
    if person:
        forget_face(person, db)
        db.commit()
    return RedirectResponse("/me?off=1", status_code=303)


@app.post("/me/photos/{upload_id}/not-me", dependencies=[Depends(require_staff)])
def not_me(request: Request, upload_id: int, db: Session = Depends(get_db)):
    person = signed_in_person(request, db)
    if person:
        db.execute(update(PersonPhoto).where(PersonPhoto.person_id == person.id, PersonPhoto.upload_id == upload_id).values(hidden=True))
        db.commit()
    return RedirectResponse("/me", status_code=303)


@app.get("/crew", dependencies=[Depends(require_staff)])
def crew(request: Request, db: Session = Depends(get_db)):
    rows = db.execute(select(Person, func.count(PersonPhoto.id)).outerjoin(PersonPhoto, (PersonPhoto.person_id == Person.id) & PersonPhoto.hidden.is_(False)).where(Person.active.is_(True), Person.faces_on.is_(True)).group_by(Person.id).order_by(func.lower(Person.name))).all()
    return templates.TemplateResponse(request, "crew.html", {"rows": rows})


@app.get("/crew/{person_id}", dependencies=[Depends(require_staff)])
def crew_person(request: Request, person_id: int, db: Session = Depends(get_db)):
    person = db.get(Person, person_id)
    if not person or not person.active or not person.faces_on:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(request, "crew_person.html", {"person": person, "photos": photos_of(person, db)})


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


def can_edit_board(request: Request):
    return not request.session.get("guest") and bool(request.session.get("admin") or request.session.get("staff"))


def require_board_writer(request: Request):
    require_staff(request)


def board_args(request: Request, day: str, meal: str):
    try:
        return board_core.resolve_round(day, meal, LOCAL_TZ)
    except ValueError:
        return board_core.current_round(LOCAL_TZ)


def board_back(day: date, meal: str, tab: str = ""):
    params = [] if (day, meal) == board_core.current_round(LOCAL_TZ) else [f"day={day.isoformat()}", f"meal={meal}"]
    if tab in ("tasks", "moves", "shifts", "here"):
        params.append(f"tab={tab}")
    return "/" + ("?" + "&".join(params) if params else "")


def actor(request: Request):
    return request.session.get("person") or ("Admin" if request.session.get("admin") else "Crew")


@app.get("/", dependencies=[Depends(require_viewer)])
def board_page(request: Request, day: str = "", meal: str = "", tab: str = ""):
    chosen, meal = board_args(request, day, meal)
    allowed = board_core.recent_rounds(LOCAL_TZ)
    if (chosen, meal) != allowed[0] and not (request.session.get("admin") and (chosen, meal) in allowed):
        return RedirectResponse("/" + (f"?tab={tab}" if tab in ("tasks", "moves", "shifts", "here") else ""), status_code=303)
    with engine.begin() as conn:
        board_core.prune_rounds(conn, LOCAL_TZ)
        board_core.roll_tasks(conn, *board_core.current_round(LOCAL_TZ))
    history = None
    if request.session.get("admin"):
        place = allowed.index((chosen, meal))
        label = lambda pair: f"{board_core.MEALS[pair[1]]} {'today' if pair[0] == allowed[0][0] else pair[0].strftime('%a %b %-d')}"
        older = allowed[place + 1] if place + 1 < len(allowed) else None
        newer = allowed[place - 1] if place > 0 else None
        with engine.connect() as conn:
            done = board_core.done_between(conn, *board_core.round_window(chosen, meal, LOCAL_TZ)) if place else []
        history = {
            "older": {"href": f"/?day={older[0].isoformat()}&meal={older[1]}", "label": label(older)} if older else None,
            "newer": {"href": "/" if place == 1 else f"/?day={newer[0].isoformat()}&meal={newer[1]}", "label": "Now" if place == 1 else label(newer)} if newer else None,
            "done": done, "kept": len(allowed) - 1,
        }
    with engine.connect() as conn:
        board = board_core.build_board(conn, chosen, meal)
        task_columns = board_core.tasks(conn)
        dogs = board_core.rows(conn, "SELECT id, name FROM dogs WHERE present ORDER BY lower(name)")
        pending = board_core.changes(conn, actor(request))
        meanings = board_core.flag_meanings(conn)
    live = (chosen, meal) == board_core.current_round(LOCAL_TZ)
    early = live and (chosen, meal) != board_core.current_round(LOCAL_TZ, clock_only=True)
    now = datetime.now(LOCAL_TZ)
    moves = []
    if tab == "moves":
        with engine.connect() as conn:
            days = board_core.movements(conn, now.date(), board_core.MOVES_DAYS)
        for offset, group in enumerate(days):
            day_value = date.fromisoformat(group["day"])
            for event in group["events"]:
                event["past"] = offset == 0 and event["time"] and datetime.strptime(event["time"], "%I:%M %p").time() < now.time()
                event["today"] = offset == 0
            moves.append({"label": "Today" if offset == 0 else "Tomorrow" if offset == 1 else day_value.strftime("%A"), "date": day_value.strftime("%b %-d"), "events": group["events"]})
    here = None
    if tab == "here":
        with engine.connect() as conn:
            here = board_core.here_now(conn, now.date())
    shift_days, crew = [], []
    with engine.connect() as conn:
        crew = board_core.crew_names(conn)
        if tab == "shifts":
            shift_days = board_core.shifts(conn, now.date(), board_core.MOVES_DAYS, now)
    for offset, group in enumerate(shift_days):
        day_value = date.fromisoformat(group["day"])
        group.update(label="Today" if offset == 0 else "Tomorrow" if offset == 1 else day_value.strftime("%A"), date=day_value.strftime("%b %-d"))
    changed = {}
    for change in pending:
        changed.setdefault(f"{change['target']}:{change['target_id']}", []).append(change)
    return templates.TemplateResponse(request, "board.html", {
        "shift_days": shift_days, "here": here, "meanings": meanings, "crew": crew, "me": request.session.get("person") or "", "history": history,
        "can_edit": can_edit_board(request), "changes": pending, "changed": changed,
        "board": board, "early": early, "day": chosen, "meal": meal, "tab": tab if tab in ("tasks", "moves", "shifts", "here") else "feed", "live": live, "moves": moves, "round_times": {"morning": board_core.clock(board_core.MORNING_START), "evening": board_core.clock(board_core.EVENING_START)},
        "meals": board_core.MEALS, "statuses": board_core.STATUSES, "flag_colors": board_core.FLAG_COLORS, "repeats": board_core.REPEATS, "columns": board_core.COLUMNS, "tasks": task_columns, "dogs": dogs,
        "flag_colors": board_core.FLAG_COLORS, "back": board_back(chosen, meal, tab), "helper": assistant.ENABLED and can_edit_board(request),
        "state_url": "/board/state" if live else f"/board/state?day={chosen.isoformat()}&meal={meal}",
    })


@app.get("/board/state", dependencies=[Depends(require_viewer)])
def board_state(request: Request, day: str = "", meal: str = ""):
    chosen, meal = board_args(request, day, meal)
    with engine.connect() as conn:
        board = board_core.build_board(conn, chosen, meal)
        task_columns = board_core.tasks(conn)
    return {"version": board["version"] + hashlib.sha1(json.dumps(task_columns, sort_keys=True).encode()).hexdigest()[:8]}


@app.get("/board/changes", dependencies=[Depends(require_viewer)])
def board_changes(request: Request):
    stamp = lambda value: hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]
    day, meal = board_core.current_round(LOCAL_TZ)
    now = datetime.now(LOCAL_TZ)
    with engine.connect() as conn:
        board = board_core.build_board(conn, day, meal)
        return {
            "round": {"day": day.isoformat(), "meal": meal},
            "feeding": board["version"],
            "tasks": stamp(board_core.tasks(conn)),
            "in_out": stamp(board_core.movements(conn, now.date(), board_core.MOVES_DAYS)),
            "shifts": stamp(board_core.shifts(conn, now.date(), board_core.MOVES_DAYS, now)),
            "pending": stamp([change["id"] for change in board_core.changes(conn, actor(request))]),
        }


@app.get("/board/pending", dependencies=[Depends(require_viewer)])
def board_pending(request: Request, hours: int | None = None):
    with engine.connect() as conn:
        found = board_core.changes(conn, actor(request), hours)
    return {"viewer": actor(request), "count": len(found), "changes": found}


@app.post("/board/pending/seen", dependencies=[Depends(require_staff)])
async def board_pending_seen(request: Request):
    if "application/json" in request.headers.get("content-type", ""):
        body = await request.json()
        ids, back = body.get("ids"), "/"
    else:
        form = await request.form()
        ids = [int(value) for value in form.getlist("id") if str(value).isdigit()] or None
        back = str(form.get("next") or "/")
    with engine.begin() as conn:
        marked = board_core.mark_seen(conn, actor(request), [int(value) for value in ids] if ids else None)
    if "application/json" in request.headers.get("accept", "") or "application/json" in request.headers.get("content-type", ""):
        return {"ok": True, "marked": marked}
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/", status_code=303)


@app.post("/board/status", dependencies=[Depends(require_board_writer)])
def board_status(request: Request, dog_id: int = Form(...), status: str = Form(...), day: str = Form(""), meal: str = Form(""), note: str = Form(""), next: str = Form("/")):
    chosen, meal = board_args(request, day, meal)
    with engine.begin() as conn:
        board_core.set_status(conn, chosen, meal, [dog_id], status, actor(request))
        if status == "skipped" and note.strip():
            board_core.set_card_note(conn, chosen, meal, dog_id, note, actor(request))
    if "application/json" in request.headers.get("accept", ""):
        return {"ok": True}
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)


@app.post("/board/note", dependencies=[Depends(require_board_writer)])
def board_note(request: Request, dog_id: int = Form(...), note: str = Form(""), day: str = Form(""), meal: str = Form(""), next: str = Form("/")):
    chosen, meal = board_args(request, day, meal)
    with engine.begin() as conn:
        board_core.set_card_note(conn, chosen, meal, dog_id, note, actor(request))
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)


@app.post("/board/restock", dependencies=[Depends(require_board_writer)])
def board_restock(request: Request, dog_id: int = Form(0), day: str = Form(""), meal: str = Form(""), next: str = Form("/")):
    chosen, meal = board_args(request, day, meal)
    with engine.begin() as conn:
        board_core.set_restocked(conn, chosen, meal, [dog_id] if dog_id else None, actor(request))
    if "application/json" in request.headers.get("accept", ""):
        return {"ok": True}
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)


def card_state(dog_id: int, db: Session):
    dog = get_dog(dog_id, db)
    with engine.connect() as conn:
        found = board_core.rows(conn, "SELECT flags, flag_notes, section, arrival, departure, arrival_time, departure_time, feed_note, eats_last, feeding_text FROM dogs WHERE id = :id", id=dog_id)[0]
        items = board_core.sheet(conn, dog_id)
        zones = board_core.zone_names(conn)
        meanings = board_core.flag_meanings(conn)
    return {
        "flags": board_core.flag_list(found["flags"]), "flag_notes": board_core.flag_notes(found["flag_notes"]), "meanings": meanings, "zone": found["section"], "zones": zones,
        "arrival": found["arrival"].isoformat() if found["arrival"] else "", "departure": found["departure"].isoformat() if found["departure"] else "",
        "arrival_time": found["arrival_time"].strftime("%H:%M") if found["arrival_time"] else "", "departure_time": found["departure_time"].strftime("%H:%M") if found["departure_time"] else "",
        "dates": stay_range(found["arrival"], found["departure"]) if found["arrival"] or found["departure"] else "No dates",
        "feed_note": found["feed_note"], "eats_last": bool(found["eats_last"]), "instructions": found["feeding_text"],
        "lines": {meal: [{key: item[key] for key in ("kind", "spot", "amount", "what", "note", "unsure")} for item in items if item["meal"] == meal] for meal in board_core.MEALS},
        "cover": dog.cover_photo_id, "photos": [{"id": photo.id, "thumb": storage.small_url(photo.thumb_key), "w": photo.width, "h": photo.height} for photo in dog.photos[:48]],
    }


@app.get("/dogs/{dog_id}/card", dependencies=[Depends(require_board_writer)])
def card_read(dog_id: int, db: Session = Depends(get_db)):
    return card_state(dog_id, db)


@app.post("/dogs/{dog_id}/card", dependencies=[Depends(require_board_writer)])
def card_write(request: Request, dog_id: int, flags: list[str] = Form([]), flags_set: str = Form(""), zone: str | None = Form(None), arrival: str | None = Form(None), departure: str | None = Form(None), arrival_time: str | None = Form(None), departure_time: str | None = Form(None), feed_note: str | None = Form(None), eats_last: str | None = Form(None), instructions: str | None = Form(None), note_flag: str = Form(""), flag_note: str = Form(""), db: Session = Depends(get_db)):
    get_dog(dog_id, db)
    with engine.begin() as conn:
        if note_flag:
            board_core.set_flag_note(conn, dog_id, note_flag, flag_note, by=actor(request))
        if instructions is not None:
            board_core.set_sheet(conn, dog_id, board_core.read_sheet(instructions), feed_note=feed_note, eats_last=eats_last == "1" if eats_last is not None else None, by=actor(request), instructions=instructions)
        board_core.update_dog(conn, dog_id, zone=zone, flags=flags if flags_set else None, arrival=arrival, departure=departure, arrival_time=arrival_time, departure_time=departure_time,
                              feed_note=feed_note if instructions is None else None, eats_last=(eats_last == "1") if eats_last is not None and instructions is None else None, by=actor(request))
    db.expire_all()
    return card_state(dog_id, db)


@app.post("/board/flag-meaning", dependencies=[Depends(require_board_writer)])
def board_flag_meaning(request: Request, flag: str = Form(...), meaning: str = Form("")):
    with engine.begin() as conn:
        return board_core.set_flag_meaning(conn, flag, meaning, actor(request))


@app.post("/board/finish-round", dependencies=[Depends(require_board_writer)])
def board_finish_round(request: Request, action: str = Form("finish")):
    with engine.begin() as conn:
        board_core.finish_round(conn, LOCAL_TZ, actor(request), undo=action == "undo")
    return RedirectResponse("/", status_code=303)


@app.post("/board/zone", dependencies=[Depends(require_board_writer)])
def board_zone(request: Request, dog_id: int = Form(...), zone: str = Form(...), order: str = Form("")):
    with engine.begin() as conn:
        board_core.update_dog(conn, dog_id, zone=zone, by=actor(request))
        if order:
            board_core.order_zone(conn, [int(value) for value in order.split(",") if value.isdigit()], zone, actor(request))
    return {"ok": True}


@app.post("/board/shifts", dependencies=[Depends(require_board_writer)])
def board_shift(request: Request, day: str = Form(...), shift: str = Form(...), action: str = Form("join"), person: str = Form(""), next: str = Form("/?tab=shifts")):
    name = person.strip() or request.session.get("person") or ""
    if not request.session.get("admin") and name.lower() != (request.session.get("person") or "").lower():
        raise HTTPException(status_code=403, detail="Volunteers can only add or remove themselves")
    if not name:
        return RedirectResponse("/?tab=shifts&error=name", status_code=303)
    with engine.begin() as conn:
        if action == "join":
            board_core.join_shift(conn, date.fromisoformat(day), shift, name, by=actor(request))
        else:
            board_core.mark_shift(conn, date.fromisoformat(day), shift, name, action, by=actor(request))
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=shifts", status_code=303)


@app.post("/board/move-notes", dependencies=[Depends(require_board_writer)])
def board_move_note(request: Request, dog_id: int = Form(...), note: str = Form(""), kind: str = Form("any"), goes_to: str | None = Form(None), next: str = Form("/?tab=moves")):
    with engine.begin() as conn:
        if goes_to is not None:
            board_core.update_dog(conn, dog_id, arrival_spot=goes_to, by=actor(request))
        if note.strip():
            board_core.add_move_note(conn, dog_id, note, kind, actor(request))
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=moves", status_code=303)


@app.post("/board/in-out", dependencies=[Depends(require_board_writer)])
def board_in_out(request: Request, dog_id: int = Form(...), kind: str = Form(...), done: str = Form("1"), reason: str = Form(""), detail: str = Form(""), next: str = Form("/?tab=moves")):
    if kind not in ("arrives", "leaves"):
        raise HTTPException(status_code=400)
    with engine.begin() as conn:
        board_core.mark_move(conn, dog_id, kind, done == "1", actor(request), datetime.now(LOCAL_TZ), reason=": ".join(part for part in (reason.strip(), detail.strip()) if part))
    if "application/json" in request.headers.get("accept", ""):
        return {"ok": True}
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=moves", status_code=303)


@app.post("/board/move-notes/{note_id}/delete", dependencies=[Depends(require_board_writer)])
def board_delete_move_note(request: Request, note_id: int, next: str = Form("/?tab=moves")):
    with engine.begin() as conn:
        board_core.delete_move_note(conn, note_id, by=actor(request))
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=moves", status_code=303)


@app.post("/board/tasks/{task_id}/assign", dependencies=[Depends(require_board_writer)])
def board_assign_task(request: Request, task_id: int, assignee: str | None = Form(None), repeat: str | None = Form(None), next: str = Form("/?tab=tasks")):
    with engine.begin() as conn:
        board_core.update_task(conn, task_id, assignee=assignee, repeat=repeat if repeat in board_core.REPEATS else None, by=actor(request))
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=tasks", status_code=303)


@app.post("/board/tasks", dependencies=[Depends(require_board_writer)])
def board_add_task(request: Request, title: str = Form(...), note: str = Form(""), column: str = Form("todo"), dog_id: str = Form(""), color: str = Form(""), due: str = Form(""), assignee: str = Form(""), planned_at: str = Form(""), zone: str = Form(""), repeat: str = Form(""), next: str = Form("/?tab=tasks")):
    with engine.begin() as conn:
        board_core.add_task(conn, title, column if column in board_core.COLUMNS else "todo", note, int(dog_id) if dog_id.isdigit() else None, zone, due, color, actor(request), assignee=assignee, planned_at=planned_at, repeat=repeat if repeat in board_core.REPEATS else "")
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=tasks", status_code=303)


@app.post("/board/tasks/{task_id}", dependencies=[Depends(require_board_writer)])
def board_move_task(request: Request, task_id: int, column: str = Form(...), position: int = Form(0), next: str = Form("/?tab=tasks")):
    with engine.begin() as conn:
        board_core.update_task(conn, task_id, column=column, position=position or None, by=actor(request))
    if "application/json" in request.headers.get("accept", ""):
        return {"ok": True}
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=tasks", status_code=303)


@app.post("/board/tasks/{task_id}/delete", dependencies=[Depends(require_board_writer)])
def board_delete_task(request: Request, task_id: int, next: str = Form("/?tab=tasks")):
    with engine.begin() as conn:
        board_core.delete_task(conn, task_id, by=actor(request))
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/?tab=tasks", status_code=303)


@app.post("/assistant/ask", dependencies=[Depends(require_board_writer)])
def assistant_ask(request: Request, words: str = Form(...), picked: list[int] = Form([])):
    if not assistant.ENABLED:
        raise HTTPException(status_code=404)
    words = " ".join(words.split())[:assistant.WORDS_MAX]
    if not words:
        return {"error": "Say or write what changed."}
    with engine.begin() as conn:
        state = assistant.read_board(conn, picked)
    try:
        plan = assistant.read_words(engine.begin, state, words, actor(request))
    except ValueError as error:
        return {"error": str(error)}
    found = assistant.propose(state, plan, words, picked)
    seen = [change["dog"] for change in found["changes"] if change["dog"]] + found["choices"]
    thumbs = dog_thumb_map([dog["id"] for dog in seen])
    for dog in seen:
        dog["thumb"] = storage.small_url(thumbs[dog["id"]]) if thumbs.get(dog["id"]) else ""
    return found


@app.post("/assistant/save", dependencies=[Depends(require_board_writer)])
def assistant_save(request: Request, order: assistant.Order):
    try:
        with engine.begin() as conn:
            return {"saved": assistant.save(conn, order, actor(request))}
    except ValueError as error:
        return {"error": str(error)}


@app.get("/dogs/{dog_id}/feeding", dependencies=[Depends(require_staff)])
def feeding_sheet(request: Request, dog_id: int, next: str = "/", db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    with engine.connect() as conn:
        items = board_core.sheet(conn, dog_id)
        zones = board_core.zone_names(conn)
        instructions = board_core.rows(conn, "SELECT feeding_text FROM dogs WHERE id = :id", id=dog_id)[0]["feeding_text"]
    photos = dog.photos[:48]
    return templates.TemplateResponse(request, "feeding.html", {"dog": dog, "items": items, "instructions": instructions, "photos": photos, "zones": zones, "meals": board_core.MEALS, "kinds": board_core.KINDS, "flag_colors": board_core.FLAG_COLORS, "flags": board_core.flag_list(dog.flags), "next": next if next.startswith("/") and not next.startswith("//") else "/"})


@app.post("/dogs/{dog_id}/feeding", dependencies=[Depends(require_board_writer)])
def save_feeding_sheet(
    request: Request,
    dog_id: int,
    instructions: str = Form(""),
    zone: str = Form(""), flags: list[str] = Form([]), feed_note: str = Form(""), eats_last: str = Form(""), departure: str = Form(""), arrival: str = Form(""), arrival_time: str = Form(""), departure_time: str = Form(""), next: str = Form("/"),
    db: Session = Depends(get_db),
):
    get_dog(dog_id, db)
    with engine.begin() as conn:
        board_core.set_sheet(conn, dog_id, board_core.read_sheet(instructions), feed_note=feed_note, eats_last=bool(eats_last), by=actor(request), instructions=instructions)
        board_core.update_dog(conn, dog_id, zone=zone, flags=flags, departure=departure, arrival=arrival, arrival_time=arrival_time, departure_time=departure_time, by=actor(request))
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)


@app.get("/dogs", dependencies=[Depends(require_viewer)])
def index(request: Request, group: str = "", show: str = "", error: str = "", db: Session = Depends(get_db)):
    group = group if group in GALLERY_GROUPS else request.session.get("group", "none")
    show = show if show in GALLERY_SHOWS else request.session.get("show", "here")
    request.session["group"], request.session["show"] = group, show
    query = select(Dog).options(selectinload(Dog.photos)).order_by(func.lower(Dog.name))
    dogs = db.scalars(query.where(Dog.present.is_(show == "here")) if show != "all" else query).all()
    rows = db.scalars(select(Section).order_by(Section.position, Section.id)).all()
    names = [row.name for row in rows]
    if group == "section":
        sections = [(row, [dog for dog in dogs if dog.section == row.name]) for row in rows]
        sections.append((None, [dog for dog in dogs if dog.section not in names]))
        sections = [(row, members) for row, members in sections if members or (row and request.session.get("admin"))]
    elif group == "date":
        stamp = lambda dog: dog.arrival or dog.created_at.date()
        dogs = sorted(dogs, key=stamp, reverse=True)
        sections = [(month, [dog for dog in dogs if stamp(dog).strftime("%B %Y") == month]) for month in dict.fromkeys(stamp(dog).strftime("%B %Y") for dog in dogs)]
    elif group == "name":
        sections = [(letter, [dog for dog in dogs if (dog.name[:1].upper() or "#") == letter]) for letter in dict.fromkeys(dog.name[:1].upper() or "#" for dog in dogs)]
    else:
        sections = [("", dogs)] if dogs else []
    away = db.scalar(select(func.count(Dog.id)).where(Dog.present.is_(False)))
    others = db.scalar(select(func.count(Upload.id)).where(Upload.status == "kept", Upload.archived_at.is_(None)))
    here = db.scalar(select(func.count(Dog.id)).where(Dog.present.is_(True)))
    return templates.TemplateResponse(request, "index.html", {"sections": sections, "total": len(dogs), "here": here, "away": away, "others": others, "backgrounds": db.scalar(select(func.count(Upload.id)).where(Upload.background.is_(True), Upload.archived_at.is_(None))), "group": group, "show": show, "groups": GALLERY_GROUPS, "shows": GALLERY_SHOWS, "error": error})


def archive_upload(upload: Upload, reason: str, db: Session):
    if upload.liked or upload.public:
        return
    now = datetime.now(UTC)
    upload.archived_at, upload.archive_reason = now, reason
    db.add(UploadEvent(upload_id=upload.id, filename=upload.filename, event="archived", detail=ARCHIVE_REASONS.get(reason, reason)))
    db.execute(update(Photo).where(Photo.upload_id == upload.id).values(archived_at=now))


@app.get("/archive", dependencies=[Depends(require_staff)])
def archive_page(request: Request, reason: str = "", db: Session = Depends(get_db)):
    query = select(Upload).where(Upload.archived_at.is_not(None))
    counts = dict(db.execute(select(Upload.archive_reason, func.count(Upload.id)).where(Upload.archived_at.is_not(None)).group_by(Upload.archive_reason)).all())
    uploads = db.scalars((query.where(Upload.archive_reason == reason) if reason in ARCHIVE_REASONS else query).order_by(Upload.archived_at.desc(), Upload.id.desc()).limit(300)).all()
    kept = {upload.id: upload for upload in db.scalars(select(Upload).where(Upload.id.in_({upload.keep_id for upload in uploads if upload.keep_id} or {-1})))}
    return templates.TemplateResponse(request, "archive.html", {"uploads": uploads, "kept": kept, "counts": counts, "reason": reason if reason in ARCHIVE_REASONS else "", "reasons": ARCHIVE_REASONS, "total": sum(counts.values())})


FIX_NAMES = {"exposure": "light", "contrast": "contrast", "white_balance": "color", "shadows": "shadows", "vibrance": "color intensity"}


@app.get("/fixed", dependencies=[Depends(require_staff)])
def fixed_page(request: Request, db: Session = Depends(get_db)):
    uploads = db.scalars(select(Upload).where(Upload.fixed_at.is_not(None), Upload.archived_at.is_(None)).order_by(Upload.fixed_at.desc(), Upload.id.desc()).limit(300)).all()
    total = db.scalar(select(func.count(Upload.id)).where(Upload.fixed_at.is_not(None), Upload.archived_at.is_(None)))
    for upload in uploads:
        upload.changes = [FIX_NAMES.get(name, name) for name in upload.fix_detail.removeprefix("fixed: ").split(", ") if name]
    return templates.TemplateResponse(request, "fixed.html", {"uploads": uploads, "total": total})


@app.post("/fixed/{upload_id}/undo", dependencies=[Depends(require_staff)])
def undo_fix(upload_id: int, db: Session = Depends(get_db)):
    upload = db.get(Upload, upload_id)
    if upload and upload.fixed_at and upload.plain_web_key:
        db.execute(update(Photo).where(Photo.upload_id == upload.id, Photo.web_key == upload.web_key).values(web_key=upload.plain_web_key, thumb_key=upload.plain_thumb_key))
        upload.web_key, upload.thumb_key, upload.fixed_at, upload.fix_detail = upload.plain_web_key, upload.plain_thumb_key, None, "undone: " + upload.fix_detail.removeprefix("fixed: ")
        db.commit()
    return RedirectResponse("/fixed", status_code=303)


@app.post("/archive/{upload_id}/restore", dependencies=[Depends(require_staff)])
def restore_upload(request: Request, upload_id: int, next: str = Form("/archive"), background: str = Form(""), db: Session = Depends(get_db)):
    upload = db.get(Upload, upload_id)
    if upload and upload.archived_at:
        if background == "1":
            set_background(request, upload, True)
        upload.archived_at, upload.archive_reason = None, "restored"
        db.add(UploadEvent(upload_id=upload.id, filename=upload.filename, event="restored", detail="restored from the archive", person=request.session.get("person", "")))
        db.execute(update(Photo).where(Photo.upload_id == upload.id).values(archived_at=None))
        db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/archive", status_code=303)


@app.post("/photos/{photo_id}/archive", dependencies=[Depends(require_staff)])
def archive_by_hand(photo_id: int, db: Session = Depends(get_db)):
    photo = get_photo(photo_id, db)
    if photo.liked or photo.public:
        return RedirectResponse(f"/dogs/{photo.dog_id}", status_code=303)
    upload = db.get(Upload, photo.upload_id) if photo.upload_id else None
    if not upload:
        upload = Upload(filename=photo.filename, content_type=photo.content_type, original_key=photo.original_key, web_key=photo.web_key, thumb_key=photo.thumb_key, width=photo.width, height=photo.height, size_bytes=photo.size_bytes, sha256="", taken_at=photo.taken_at, camera_taken_at=photo.camera_taken_at, status="done")
        db.add(upload)
        db.flush()
        photo.upload_id = upload.id
        db.flush()
    archive_upload(upload, "by_hand", db)
    db.commit()
    return RedirectResponse(f"/dogs/{photo.dog_id}", status_code=303)


@app.get("/other-photos", dependencies=[Depends(require_viewer)])
def other_photos(request: Request, db: Session = Depends(get_db)):
    uploads = db.scalars(select(Upload).where(Upload.status == "kept", Upload.archived_at.is_(None)).order_by(func.coalesce(Upload.taken_at, Upload.created_at).desc(), Upload.id.desc())).all()
    return templates.TemplateResponse(request, "other_photos.html", {"dog": SimpleNamespace(name="Happy Tails", photos=uploads), "public": True, "everyone": dog_choices(db)})


def set_background(request: Request, upload: Upload, on: bool):
    upload.background, upload.background_by = on, request.session.get("person", "") or "Admin"
    if on and upload.status == "no_dog":
        upload.status = "kept"


@app.get("/backgrounds", dependencies=[Depends(require_viewer)])
def backgrounds_page(request: Request, db: Session = Depends(get_db)):
    uploads = db.scalars(select(Upload).where(Upload.background.is_(True), Upload.archived_at.is_(None)).order_by(func.coalesce(Upload.taken_at, Upload.created_at).desc(), Upload.id.desc())).all()
    return templates.TemplateResponse(request, "backgrounds.html", {"dog": SimpleNamespace(name="Happy Tails", photos=uploads), "public": True, "backgrounds": True, "everyone": dog_choices(db)})


@app.get("/likes", dependencies=[Depends(require_staff)])
def my_likes(request: Request, db: Session = Depends(get_db)):
    person = request.session.get("person", "")
    uploads = db.scalars(select(Upload).where(Upload.id.in_(text("SELECT upload_id FROM photo_likes WHERE person = :person AND upload_id IS NOT NULL")), Upload.archived_at.is_(None)).params(person=person)).all()
    loose = db.scalars(select(Photo).where(Photo.id.in_(text("SELECT photo_id FROM photo_likes WHERE person = :person AND photo_id IS NOT NULL")), Photo.archived_at.is_(None)).params(person=person)).all()
    photos = sorted([*uploads, *loose], key=lambda photo: photo.when, reverse=True)
    return templates.TemplateResponse(request, "likes.html", {"dog": SimpleNamespace(name="Happy Tails", photos=photos), "public": True, "everyone": dog_choices(db), "like_roles": " and ".join(role.title() for role in LIKE_PRIORITY_ROLES)})


@app.get("/best", dependencies=[Depends(require_viewer)])
def best_pictures(request: Request, by: str = "", db: Session = Depends(get_db)):
    people = db.execute(text("SELECT person, count(*) AS likes FROM photo_likes WHERE person <> 'Earlier likes' GROUP BY person ORDER BY lower(person) LIKE 'lisa%' DESC, count(*) DESC, lower(person)")).all()
    chosen = next((row.person for row in people if row.person == by), "")
    rows = db.execute(text("SELECT upload_id, photo_id, count(*) AS likes, array_agg(person ORDER BY created_at) FILTER (WHERE person <> 'Earlier likes') AS liked_by, max(created_at) AS latest FROM photo_likes WHERE (CAST(:by AS TEXT) = '' OR coalesce(upload_id, -photo_id) IN (SELECT coalesce(upload_id, -photo_id) FROM photo_likes WHERE person = :by)) GROUP BY upload_id, photo_id ORDER BY count(*) DESC, max(created_at) DESC LIMIT 300"), {"by": chosen}).all()
    uploads = {upload.id: upload for upload in db.scalars(select(Upload).where(Upload.id.in_([row.upload_id for row in rows if row.upload_id] or [-1]), Upload.archived_at.is_(None)))}
    loose = {photo.id: photo for photo in db.scalars(select(Photo).options(selectinload(Photo.dog)).where(Photo.id.in_([row.photo_id for row in rows if row.photo_id and not row.upload_id] or [-1]), Photo.archived_at.is_(None)))}
    names = {}
    for row in db.execute(text("SELECT p.upload_id, d.name FROM dog_photos p JOIN dogs d ON d.id = p.dog_id WHERE p.upload_id = ANY(:ids) AND p.archived_at IS NULL ORDER BY p.id"), {"ids": list(uploads) or [-1]}):
        names.setdefault(row.upload_id, []).append(row.name)
    photos = []
    for row in rows:
        image = uploads.get(row.upload_id) if row.upload_id else loose.get(row.photo_id)
        if image is None:
            continue
        dogs = ", ".join(dict.fromkeys(names.get(row.upload_id, []))) if row.upload_id else image.dog.name
        image.names = f"{row.likes} like{'' if row.likes == 1 else 's'}" + (f" · {dogs}" if dogs else "")
        photos.append(image)
    return templates.TemplateResponse(request, "best.html", {"dog": SimpleNamespace(name="Happy Tails", photos=photos), "photo_groups": [("Most liked first", photos)] if photos else [], "people": people, "chosen": chosen, "public": True, "everyone": dog_choices(db) if request.session.get("admin") or request.session.get("staff") else []})


@app.get("/group-photos", dependencies=[Depends(require_viewer)])
def group_photos(request: Request, db: Session = Depends(get_db)):
    many = select(Face.upload_id).where(Face.upload_id.is_not(None), Face.excluded == "").group_by(Face.upload_id).having(func.count(Face.id) >= MANY_DOGS)
    uploads = db.scalars(select(Upload).where(Upload.id.in_(many), Upload.archived_at.is_(None)).order_by(func.coalesce(Upload.taken_at, Upload.created_at).desc(), Upload.id.desc())).all()
    return templates.TemplateResponse(request, "group_photos.html", {"dog": SimpleNamespace(name="Happy Tails", photos=uploads), "public": True, "many": MANY_DOGS, "everyone": dog_choices(db)})


@app.get("/away", dependencies=[Depends(require_viewer)])
def away_page(request: Request, db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.present.is_(False)).order_by(Dog.departure.desc().nulls_last(), Dog.name)).all()
    return templates.TemplateResponse(request, "away.html", {"dogs": dogs, "can": permissions(request, db)})


@app.get("/checkin", dependencies=[Depends(require_staff)])
def checkin_page(request: Request, db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.present.desc(), Dog.name)).all()
    return templates.TemplateResponse(request, "checkin.html", {"dogs": dogs, "can": permissions(request, db)})


@app.post("/dogs/{dog_id}/check", dependencies=[Depends(require_staff)])
def check_dog(request: Request, dog_id: int, action: str = Form(...), next: str = Form(""), db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    if action not in ACTIONS or not permissions(request, db)[action]:
        raise HTTPException(status_code=403)
    if dog.present != (action == "check_in"):
        dog.present = action == "check_in"
        if dog.present:
            dog.arrival = date.today()
            dog.departure = None
        else:
            dog.departure = date.today()
        dog.visits.append(Visit(action=action, person=request.session.get("person", "")))
        db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else f"/dogs/{dog_id}", status_code=303)


@app.get("/api/dogs", dependencies=[Depends(require_staff)])
def api_dogs(db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.name)).all()
    return {
        "sections": section_names(db),
        "dogs": [{"id": dog.id, "name": dog.name, "section": dog.section, "present": dog.present, "photos": len(dog.photos), "thumbs": [storage.url(photo.thumb_key) for photo in dog.photos[:6]]} for dog in dogs],
    }


@app.get("/upload", dependencies=[Depends(require_staff)])
def upload_picker(request: Request, db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.present.is_(True)).order_by(Dog.name)).all()
    return templates.TemplateResponse(request, "upload.html", {"dogs": dogs})


@app.get("/sections", dependencies=[Depends(require_staff)])
def sections_page(request: Request, error: str = "", db: Session = Depends(get_db)):
    sections = db.scalars(select(Section).order_by(Section.position, Section.id)).all()
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.present.is_(True)).order_by(Dog.name)).all()
    names = [section.name for section in sections]
    groups = {name: [dog for dog in dogs if dog.section == name] for name in names}
    unsorted = [dog for dog in dogs if dog.section not in names]
    return templates.TemplateResponse(request, "sections.html", {"sections": sections, "groups": groups, "unsorted": unsorted, "names": names, "error": error})


@app.post("/dogs/move", dependencies=[Depends(require_staff)])
def move_dogs(dog_ids: list[int] = Form([]), section: str = Form(""), db: Session = Depends(get_db)):
    if dog_ids:
        db.execute(update(Dog).where(Dog.id.in_(dog_ids)).values(section=section if section in section_names(db) else ""))
        db.commit()
    return RedirectResponse("/sections", status_code=303)


@app.post("/sections", dependencies=[Depends(require_admin)])
def create_section(name: str = Form(...), next: str = Form("/sections"), db: Session = Depends(get_db)):
    back = next if next.startswith("/") and not next.startswith("//") else "/sections"
    name = name.strip()[:80]
    if not name or name in section_names(db):
        return RedirectResponse(back + ("&" if "?" in back else "?") + "error=exists" if name else back, status_code=303)
    db.add(Section(name=name, position=(db.scalar(select(func.max(Section.position))) or 0) + 1))
    db.commit()
    return RedirectResponse(back, status_code=303)


@app.post("/sections/{section_id}", dependencies=[Depends(require_admin)])
def rename_section(section_id: int, name: str = Form(...), db: Session = Depends(get_db)):
    section = get_section(section_id, db)
    name = name.strip()[:80]
    if not name or name == section.name:
        return RedirectResponse("/sections", status_code=303)
    if name in section_names(db):
        return RedirectResponse("/sections?error=exists", status_code=303)
    db.execute(update(Dog).where(Dog.section == section.name).values(section=name))
    section.name = name
    db.commit()
    return RedirectResponse("/sections", status_code=303)


@app.post("/sections/{section_id}/move", dependencies=[Depends(require_admin)])
def move_section(section_id: int, direction: str = Form(...), db: Session = Depends(get_db)):
    sections = list(db.scalars(select(Section).order_by(Section.position, Section.id)))
    index = sections.index(get_section(section_id, db))
    target = index - 1 if direction == "up" else index + 1
    if 0 <= target < len(sections):
        sections[index], sections[target] = sections[target], sections[index]
        for position, section in enumerate(sections):
            section.position = position
        db.commit()
    return RedirectResponse("/sections", status_code=303)


@app.post("/sections/{section_id}/delete", dependencies=[Depends(require_admin)])
def delete_section(section_id: int, next: str = Form("/sections"), db: Session = Depends(get_db)):
    section = get_section(section_id, db)
    db.execute(update(Dog).where(Dog.section == section.name).values(section=""))
    db.delete(section)
    db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/sections", status_code=303)


@app.get("/dogs/new", dependencies=[Depends(require_staff)])
def new_dog(request: Request, face: int = 0, photo: int = 0, db: Session = Depends(get_db)):
    found = db.get(Face, face) if face else None
    picked = db.get(Photo, photo) if photo else None
    image = found.upload if found and found.upload else picked
    return templates.TemplateResponse(request, "new_dog.html", {"sections": section_names(db), "sizes": SIZES, "face": found if image else None, "picked": picked if not found else None, "image": image})


@app.post("/dogs", dependencies=[Depends(require_staff)])
def create_dog(request: Request, name: str = Form(...), section: str = Form(""), size: str = Form(""), photo: UploadFile | None = None, face_id: int = Form(0), photo_id: int = Form(0), db: Session = Depends(get_db)):
    dog = Dog(name=name.strip()[:120], section=section if section in section_names(db) else "", size=size if size in SIZES else "", share_token=secrets.token_urlsafe(16), arrival=date.today())
    dog.visits.append(Visit(action="check_in", person=request.session.get("person", "")))
    db.add(dog)
    db.commit()
    if photo and photo.filename:
        add_photo(dog, photo.file.read(), photo.filename, photo.content_type or "image/jpeg", db)
    face = db.get(Face, face_id) if face_id else None
    if face and face.upload_id:
        if face.dog_id:
            move_face(face, dog.id, db)
        else:
            link_photo(face.upload, dog.id, db)
        face.dog_id, face.candidates, face.group_key, face.checked_at, face.confirmed, face.review = dog.id, [], None, datetime.now(UTC), True, False
        db.flush()
        dog.cover_photo_id = dog.cover_photo_id or db.scalar(select(Photo.id).where(Photo.upload_id == face.upload_id, Photo.dog_id == dog.id))
        db.commit()
    elif photo_id and db.get(Photo, photo_id):
        reassign_photo(photo_id, str(dog.id), "", db)
        db.commit()
    return RedirectResponse(f"/dogs/{dog.id}", status_code=303)


@app.get("/dogs/{dog_id}", dependencies=[Depends(require_viewer)])
def dog_detail(request: Request, dog_id: int, db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    others = db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.id != dog_id).order_by(Dog.present.desc(), Dog.name)).all()
    marks = db.execute(select(Face.upload_id, Face.photo_id, Face.reference, Face.pinned).where(Face.dog_id == dog.id, Face.reference.is_(True) | Face.pinned.is_(True))).all()
    references = {("upload", row.upload_id) if row.upload_id else ("photo", row.photo_id): "pinned" if row.pinned else "auto" for row in marks}
    reference_photos = [photo for photo in dog.photos if references.get(("upload", photo.upload_id) if photo.upload_id else ("photo", photo.id))]
    photo_groups = ([("Reference photos", reference_photos)] if reference_photos else []) + by_day([photo for photo in dog.photos if photo not in reference_photos])
    return templates.TemplateResponse(request, "dog.html", {"dog": dog, "share": share_links(request, dog), "others": others, "can": permissions(request, db), "references": references, "photo_groups": photo_groups, "reference_count": sum(row.reference for row in marks), "confirmed_count": db.scalar(select(func.count(Face.id)).where(Face.dog_id == dog.id, Face.confirmed.is_(True), Face.excluded == "")), "below_standard": db.scalar(select(func.count(Photo.id)).where(Photo.dog_id == dog.id, Photo.archived_at.is_(None), Photo.quality_hidden_at.is_not(None)))})


@app.post("/photos/{photo_id}/reference", dependencies=[Depends(require_staff)])
def toggle_reference(request: Request, photo_id: int, value: str = Form(""), db: Session = Depends(get_db)):
    photo = get_photo(photo_id, db)
    faces = db.scalars(select(Face).where(Face.upload_id == photo.upload_id, Face.dog_id == photo.dog_id) if photo.upload_id else select(Face).where(Face.photo_id == photo.id)).all()
    if not faces:
        return JSONResponse({"error": "no_face"}, status_code=409)
    if value == "1" and db.scalar(select(func.count(Face.id)).where(Face.dog_id == photo.dog_id, Face.pinned.is_(True))) >= REFERENCE_MAX:
        return JSONResponse({"error": "full"}, status_code=409)
    token = remember_step(photo.upload_id, db)
    for face in faces[:1]:
        face.pinned = value == "1"
        face.reference = value == "1"
        face.skip_reference = value != "1"
        face.confirmed, face.review, face.excluded, face.checked_at = True, False, "", datetime.now(UTC)
    log_change(request, db, "reference", [token])
    db.commit()
    start_recognizer()
    return JSONResponse({"ok": True})


@app.get("/dogs/{dog_id}/edit", dependencies=[Depends(require_staff)])
def edit_dog(request: Request, dog_id: int, db: Session = Depends(get_db)):
    others = db.execute(select(Dog, func.count(Photo.id)).outerjoin(Photo, (Photo.dog_id == Dog.id) & Photo.archived_at.is_(None) & Photo.quality_hidden_at.is_(None)).where(Dog.id != dog_id).group_by(Dog.id).order_by(func.lower(Dog.name), Dog.id)).all()
    merge = db.scalar(select(DogMerge).where(DogMerge.target_id == dog_id, DogMerge.undone_at.is_(None)).order_by(DogMerge.id.desc()))
    pairs = db.execute(select(LookAlike.id, Dog).join(Dog, Dog.id == (LookAlike.dog_a + LookAlike.dog_b - dog_id)).where((LookAlike.dog_a == dog_id) | (LookAlike.dog_b == dog_id)).order_by(Dog.name)).all()
    return templates.TemplateResponse(request, "edit_dog.html", {"dog": get_dog(dog_id, db), "sections": section_names(db), "sizes": SIZES, "others": others, "merge": merge, "look_alikes": pairs})


@app.post("/dogs/{dog_id}", dependencies=[Depends(require_staff)])
def update_dog(
    dog_id: int,
    name: str = Form(...),
    section: str = Form(""),
    size: str = Form(""),
    arrival: str = Form(""),
    departure: str = Form(""),
    owner_name: str = Form(""),
    owner_phone: str = Form(""),
    owner_email: str = Form(""),
    notes: str = Form(""),
    db: Session = Depends(get_db),
):
    dog = get_dog(dog_id, db)
    dog.name = name.strip()[:120] or dog.name
    dog.section = section if section in section_names(db) else ""
    dog.size = size if size in SIZES else ""
    dog.arrival = parse_date(arrival)
    dog.departure = parse_date(departure)
    dog.owner_name = owner_name.strip()[:160]
    dog.owner_phone = owner_phone.strip()[:40]
    dog.owner_email = owner_email.strip()[:200]
    dog.notes = notes.strip()
    db.commit()
    return RedirectResponse(f"/dogs/{dog_id}", status_code=303)


@app.post("/dogs/{dog_id}/delete", dependencies=[Depends(require_admin)])
def delete_dog(dog_id: int, db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    for photo in list(dog.photos):
        remove_photo(photo, db)
    db.execute(update(Face).where(Face.dog_id == dog_id).values(dog_id=None, group_key=-1))
    db.delete(dog)
    db.commit()
    return RedirectResponse("/dogs", status_code=303)


@app.post("/dogs/{dog_id}/merge", dependencies=[Depends(require_admin)])
def merge_dog(dog_id: int, into: int = Form(...), db: Session = Depends(get_db)):
    source, target = get_dog(dog_id, db), get_dog(into, db)
    if source.id == target.id:
        return RedirectResponse(f"/dogs/{dog_id}/edit", status_code=303)
    columns = [column.name for column in Dog.__table__.columns]
    snapshot = {name: (value.isoformat() if isinstance(value, (date, datetime)) else value) for name in columns for value in [getattr(source, name)]}
    shared = set(db.scalars(select(Photo.upload_id).where(Photo.dog_id == source.id, Photo.upload_id.in_(select(Photo.upload_id).where(Photo.dog_id == target.id)))))
    for photo in db.scalars(select(Photo).where(Photo.dog_id == source.id, Photo.upload_id.in_(shared or {-1}))).all():
        kept = db.scalar(select(Photo.id).where(Photo.dog_id == target.id, Photo.upload_id == photo.upload_id))
        db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=kept))
        db.delete(photo)
    db.flush()
    photo_ids = list(db.scalars(select(Photo.id).where(Photo.dog_id == source.id)))
    face_ids = list(db.scalars(select(Face.id).where(Face.dog_id == source.id)))
    predicted_ids = list(db.scalars(select(Face.id).where(Face.predicted_dog_id == source.id)))
    visit_ids = list(db.scalars(select(Visit.id).where(Visit.dog_id == source.id)))
    db.execute(update(Photo).where(Photo.id.in_(photo_ids or [-1])).values(dog_id=target.id))
    db.execute(update(Face).where(Face.id.in_(face_ids or [-1])).values(dog_id=target.id))
    db.execute(update(Face).where(Face.id.in_(predicted_ids or [-1])).values(predicted_dog_id=target.id))
    db.execute(update(Face).where(Face.candidates.any(source.id)).values(candidates=func.array_replace(Face.candidates, source.id, target.id)))
    db.execute(update(Face).where(Face.not_dogs.any(source.id)).values(not_dogs=func.array_replace(Face.not_dogs, source.id, target.id)))
    db.execute(update(Visit).where(Visit.id.in_(visit_ids or [-1])).values(dog_id=target.id))
    for name in ("section", "size", "owner_name", "owner_phone", "owner_email", "notes", "arrival", "departure"):
        if not getattr(target, name) and getattr(source, name):
            setattr(target, name, getattr(source, name))
    if not target.cover_photo_id and source.cover_photo_id in photo_ids:
        target.cover_photo_id = source.cover_photo_id
    db.add(DogMerge(source_id=source.id, target_id=target.id, source_name=source.name, snapshot=json.dumps(snapshot), photo_ids=photo_ids, face_ids=face_ids, predicted_ids=predicted_ids, visit_ids=visit_ids, shared_uploads=sorted(shared)))
    db.execute(delete(Dog).where(Dog.id == source.id))
    db.commit()
    MIXED_CACHE.update(key=None)
    return RedirectResponse(f"/dogs/{target.id}", status_code=303)


@app.post("/dogs/{dog_id}/merge/{merge_id}/undo", dependencies=[Depends(require_admin)])
def undo_merge(dog_id: int, merge_id: int, db: Session = Depends(get_db)):
    merge = db.get(DogMerge, merge_id)
    if not merge or merge.undone_at or merge.target_id != dog_id or db.get(Dog, merge.source_id):
        return RedirectResponse(f"/dogs/{dog_id}/edit", status_code=303)
    values = json.loads(merge.snapshot)
    for name in ("arrival", "departure"):
        values[name] = date.fromisoformat(values[name]) if values.get(name) else None
    values["created_at"] = datetime.fromisoformat(values["created_at"]) if values.get("created_at") else None
    db.add(Dog(**values))
    db.flush()
    db.execute(update(Photo).where(Photo.id.in_(merge.photo_ids or [-1])).values(dog_id=merge.source_id))
    db.execute(update(Face).where(Face.id.in_(merge.face_ids or [-1])).values(dog_id=merge.source_id))
    db.execute(update(Face).where(Face.id.in_(merge.predicted_ids or [-1])).values(predicted_dog_id=merge.source_id))
    db.execute(update(Visit).where(Visit.id.in_(merge.visit_ids or [-1])).values(dog_id=merge.source_id))
    for upload in db.scalars(select(Upload).where(Upload.id.in_(merge.shared_uploads or [-1]))):
        link_photo(upload, merge.source_id, db)
    target = db.get(Dog, dog_id)
    if target and target.cover_photo_id in merge.photo_ids:
        target.cover_photo_id = None
    merge.undone_at = datetime.now(UTC)
    db.commit()
    MIXED_CACHE.update(key=None)
    return RedirectResponse(f"/dogs/{merge.source_id}", status_code=303)


@app.post("/dogs/{dog_id}/photos", dependencies=[Depends(require_staff)])
def upload_photos(request: Request, dog_id: int, files: list[UploadFile], db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    for upload in files:
        add_photo(dog, upload.file.read(), upload.filename or "photo.jpg", upload.content_type or "image/jpeg", db)
    start_recognizer()
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"count": len(dog.photos)})
    return RedirectResponse(f"/dogs/{dog_id}", status_code=303)


@app.post("/photos/{photo_id}/cover", dependencies=[Depends(require_staff)])
def set_cover(photo_id: int, db: Session = Depends(get_db)):
    photo = get_photo(photo_id, db)
    return RedirectResponse(f"/dogs/{photo.dog_id}/cover?photo={photo.id}", status_code=303)


@app.get("/dogs/{dog_id}/cover", dependencies=[Depends(require_staff)])
def cover_editor(request: Request, dog_id: int, photo: int | None = None, db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    chosen = db.get(Photo, photo) if photo else db.get(Photo, dog.cover_photo_id) if dog.cover_photo_id else None
    if not chosen or chosen.dog_id != dog.id:
        chosen = dog.photos[-1] if dog.photos else None
    if not chosen:
        return RedirectResponse(f"/dogs/{dog.id}", status_code=303)
    crop = [float(value) for value in dog.cover_crop.split(",")[1:]] if dog.cover_crop.startswith(f"{chosen.id},") else []
    return templates.TemplateResponse(request, "cover.html", {"dog": dog, "photo": chosen, "crop": crop})


@app.post("/dogs/{dog_id}/cover", dependencies=[Depends(require_staff)])
def save_cover(dog_id: int, photo_id: int = Form(...), left: float = Form(0.0), top: float = Form(0.0), size: float = Form(1.0), db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    photo = get_photo(photo_id, db)
    if photo.dog_id != dog.id:
        raise HTTPException(status_code=400)
    image = Image.open(io.BytesIO(storage.get(photo.web_key))).convert("RGB")
    side = min(image.width, image.height) * min(max(size, 0.05), 1.0)
    x = min(max(left * image.width, 0.0), image.width - side)
    y = min(max(top * image.height, 0.0), image.height - side)
    square = image.crop((round(x), round(y), round(x + side), round(y + side))).resize((720, 720), Image.LANCZOS)
    buffer = io.BytesIO()
    square.save(buffer, "JPEG", quality=88, optimize=True, progressive=True)
    key = f"covers/{dog.id}/{uuid4().hex}.jpg"
    storage.put(key, buffer.getvalue(), "image/jpeg")
    if dog.cover_key:
        storage.delete([dog.cover_key])
    dog.cover_photo_id, dog.cover_key, dog.cover_crop = photo.id, key, f"{photo.id},{x / image.width:.4f},{y / image.height:.4f},{side / min(image.width, image.height):.4f}"
    db.commit()
    return RedirectResponse(f"/dogs/{dog.id}", status_code=303)


@app.post("/photos/{photo_id}/delete", dependencies=[Depends(require_admin)])
def delete_photo(photo_id: int, db: Session = Depends(get_db)):
    photo = get_photo(photo_id, db)
    dog_id = photo.dog_id
    remove_photo(photo, db)
    db.commit()
    return RedirectResponse(f"/dogs/{dog_id}", status_code=303)


@app.post("/photos/{photo_id}/reassign", dependencies=[Depends(require_staff)])
def reassign_photo(photo_id: int, target: str = Form(""), next: str = Form(""), db: Session = Depends(get_db)):
    photo = get_photo(photo_id, db)
    dog_id = photo.dog_id
    back = next if next.startswith("/") and not next.startswith("//") else f"/dogs/{dog_id}"
    new_dog = db.get(Dog, int(target)) if target.isdigit() else None
    if new_dog and new_dog.id == dog_id:
        db.execute(update(Face).where((Face.photo_id == photo.id) | ((Face.upload_id == photo.upload_id) & (Face.dog_id == dog_id))).values(confirmed=True))
        db.commit()
        return RedirectResponse(back, status_code=303)
    if not photo.upload_id:
        if new_dog:
            photo.dog_id = new_dog.id
            db.execute(update(Face).where(Face.photo_id == photo.id).values(dog_id=new_dog.id, confirmed=True))
            db.commit()
        return RedirectResponse(back, status_code=303)
    upload = db.get(Upload, photo.upload_id)
    faces = db.scalars(select(Face).where(Face.upload_id == upload.id, Face.dog_id == dog_id)).all()
    db.delete(photo)
    for face in faces:
        face.dog_id = new_dog.id if new_dog else None
        face.group_key = None if new_dog else face.id
        face.confirmed = bool(new_dog)
    if new_dog:
        link_photo(upload, new_dog.id, db)
    db.commit()
    return RedirectResponse(back, status_code=303)


@app.post("/faces/{face_id}/include", dependencies=[Depends(require_admin)])
def include_face(face_id: int, db: Session = Depends(get_db)):
    face = db.get(Face, face_id)
    if face:
        face.excluded = ""
        if face.group_key == -3:
            face.group_key = face.id
        db.commit()
        MIXED_CACHE.update(key=None)
    return RedirectResponse("/cleanup#left-out", status_code=303)


@app.get("/cleanup", dependencies=[Depends(require_staff)])
def cleanup_page(request: Request, db: Session = Depends(get_db)):
    everyone = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.present.desc(), Dog.name)).all()
    pending = db.scalar(select(func.count(Face.id)).where(Face.dog_id.is_(None), Face.predicted_dog_id.is_(None), Face.group_key > 0, Face.upload_id.is_not(None)))
    conflicts = []
    if request.session.get("admin"):
        names = {dog.id: dog.name for dog in everyone}
        for face in db.scalars(select(Face).options(selectinload(Face.upload)).where(Face.review.is_(True), Face.dog_id.is_not(None)).order_by(Face.checked_at.desc()).limit(40)):
            ranked = sorted(dog_scores(face, db).items(), key=lambda item: -item[1])
            conflicts.append({"face": face, "chosen": names.get(face.dog_id, ""), "model": next((names.get(dog_id, "") for dog_id, _ in ranked if dog_id != face.dog_id), "")})
    names = {dog.id: dog.name for dog in everyone}
    left_out = []
    if request.session.get("admin"):
        for face in db.scalars(select(Face).options(selectinload(Face.upload)).where(Face.excluded != "", Face.dog_id.is_not(None) | (Face.excluded == "background")).order_by(Face.dog_id, Face.id).limit(120)):
            thumb = face.upload.thumb_key if face.upload else db.scalar(select(Photo.thumb_key).where(Photo.id == face.photo_id))
            if thumb:
                left_out.append({"face": face, "thumb": thumb, "dog": names.get(face.dog_id, ""), "reason": EXCLUDE_REASONS.get(face.excluded, face.excluded)})
    total_left_out = db.scalar(select(func.count(Face.id)).where(Face.excluded != "", Face.dog_id.is_not(None) | (Face.excluded == "background")))
    return templates.TemplateResponse(request, "cleanup.html", {"everyone": everyone, "pending": pending, "conflicts": conflicts, "pairs": mixed_pairs(db), "left_out": left_out, "total_left_out": total_left_out})


def cleanup_pair(dogs: list[int], db: Session):
    pair = [db.get(Dog, dog_id) for dog_id in dict.fromkeys(dogs)]
    if len(pair) != 2 or None in pair:
        raise HTTPException(status_code=303, headers={"Location": "/cleanup"})
    return pair


@app.get("/cleanup/swipe", dependencies=[Depends(require_staff)])
def swipe_page(request: Request, dogs: list[int] = Query([]), db: Session = Depends(get_db)):
    pair = cleanup_pair(dogs, db)
    ids = [dog.id for dog in pair]
    faces = db.scalars(select(Face).where(Face.dog_id.in_(ids))).all()
    labels = np.array([face.dog_id for face in faces])
    vectors = np.stack([np.frombuffer(face.vector, dtype=np.float32) for face in faces]) if faces else np.zeros((0, 1), dtype=np.float32)
    sims = vectors @ vectors.T
    np.fill_diagonal(sims, -1.0)
    uploads = np.array([face.upload_id or -1 for face in faces])
    by_photo = {(face.upload_id, face.dog_id) if face.upload_id else ("photo", face.photo_id): index for index, face in enumerate(faces)}
    seen = {dog.id: {face.upload_id for face in faces if face.dog_id == dog.id and face.upload_id} for dog in pair}
    cards = []
    for dog, other in (pair, pair[::-1]):
        for photo in dog.photos:
            index = by_photo.get((photo.upload_id, dog.id) if photo.upload_id else ("photo", photo.id))
            if index is not None and (faces[index].confirmed or faces[index].review):
                continue
            if photo.upload_id and photo.upload_id in seen[other.id]:
                continue
            score = {}
            for each in pair:
                mask = (labels == each.id) & (np.arange(len(faces)) != index) & ((uploads != uploads[index]) | (uploads == -1)) if index is not None else labels == each.id
                score[each.id] = float(np.sort(sims[index, mask])[-3:].mean()) if index is not None and mask.any() else 0.0
            cards.append({"photo": photo, "dog": dog, "face": faces[index].id if index is not None else None, "box": faces[index].box if index is not None else None, "doubt": score[other.id] - score[dog.id] if index is not None else -9.0})
    cards.sort(key=lambda card: -card["doubt"])
    return templates.TemplateResponse(request, "swipe.html", {"pair": pair, "cards": cards, "since": int(datetime.now(UTC).timestamp()), "everyone": dog_choices(db), "sorted_by_hand": sum(face.confirmed for face in faces), "ready": all(any(face.confirmed and not face.review and face.dog_id == dog_id for face in faces) for dog_id in ids)})


def move_face(face: Face, target: int, db: Session):
    old = face.dog_id
    if old == target:
        return
    face.dog_id = target
    if face.upload_id:
        link_photo(face.upload, target, db)
        db.flush()
        if old and not db.scalar(select(Face.id).where(Face.upload_id == face.upload_id, Face.dog_id == old, Face.id != face.id)):
            for photo in db.scalars(select(Photo).where(Photo.upload_id == face.upload_id, Photo.dog_id == old)).all():
                db.delete(photo)
    elif face.photo_id:
        photo = db.get(Photo, face.photo_id)
        if photo:
            photo.dog_id = target


def card_face(photo: Photo, db: Session):
    return db.scalar(select(Face).where(Face.upload_id == photo.upload_id, Face.dog_id == photo.dog_id).order_by(Face.id) if photo.upload_id else select(Face).where(Face.photo_id == photo.id))


@app.post("/cleanup/swipe", dependencies=[Depends(require_staff)])
def swipe(request: Request, photo_id: int = Form(...), choice: str = Form(...), dogs: list[int] = Form([]), db: Session = Depends(get_db)):
    pair = cleanup_pair(dogs, db)
    ids = [dog.id for dog in pair]
    photo = get_photo(photo_id, db)
    face = card_face(photo, db)
    now = datetime.now(UTC)
    token = remember_step(photo.upload_id, db)
    if choice in ("skip", "delete"):
        if choice == "delete" and (photo.liked or photo.public):
            return JSONResponse({"error": "protected"}, status_code=409)
        if not photo.upload_id or not token:
            return JSONResponse({"error": "old"}, status_code=409)
        upload = db.get(Upload, photo.upload_id)
        if choice == "delete":
            archive_upload(upload, "bad", db)
        else:
            for each in db.scalars(select(Face).where(Face.upload_id == upload.id, Face.dog_id == photo.dog_id)):
                each.dog_id, each.predicted_dog_id, each.group_key, each.excluded, each.checked_at = None, None, -3, "skipped", now
            db.flush()
            db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=None, upload_id=upload.id))
            db.execute(update(Dog).where(Dog.cover_photo_id == photo.id).values(cover_photo_id=None))
            db.delete(photo)
        log_change(request, db, "swipe", [token])
        db.commit()
        MIXED_CACHE.update(key=None)
        return JSONResponse({"ok": True, "undo": token})
    if choice.isdigit() and db.get(Dog, int(choice)):
        if face:
            move_face(face, int(choice), db)
            face.checked_at, face.confirmed, face.review = now, True, False
        elif int(choice) != photo.dog_id:
            reassign_photo(photo_id, choice, "", db)
        log_change(request, db, "swipe", [token])
        db.commit()
        return JSONResponse({"ok": True, "undo": token})
    if choice == "both":
        other = next(dog_id for dog_id in ids if dog_id != photo.dog_id)
        if face:
            face.checked_at, face.confirmed = now, True
        if photo.upload_id:
            spare = [each for each in db.scalars(select(Face).where(Face.upload_id == photo.upload_id, Face.id != (face.id if face else -1))) if each.dog_id is None or each.dog_id == other]
            refs = [np.frombuffer(each.vector, dtype=np.float32) for each in db.scalars(select(Face).where(Face.dog_id == other, Face.review.is_(False)))]
            best = max(spare, key=lambda each: max((float(ref @ np.frombuffer(each.vector, dtype=np.float32)) for ref in refs), default=0.0), default=None)
            if best:
                move_face(best, other, db)
                best.group_key, best.candidates, best.checked_at, best.confirmed = None, [], now, True
            link_photo(db.get(Upload, photo.upload_id), other, db)
        elif not db.scalar(select(Photo.id).where(Photo.original_key == photo.original_key, Photo.dog_id == other)):
            db.add(Photo(dog_id=other, filename=photo.filename, content_type=photo.content_type, original_key=photo.original_key, web_key=photo.web_key, thumb_key=photo.thumb_key, width=photo.width, height=photo.height, size_bytes=photo.size_bytes, taken_at=photo.taken_at, camera_taken_at=photo.camera_taken_at, indexed=True))
        log_change(request, db, "swipe", [token])
        db.commit()
        return JSONResponse({"ok": True, "undo": token})
    upload_id = photo.upload_id
    if not upload_id:
        upload = Upload(filename=photo.filename, content_type=photo.content_type, original_key=photo.original_key, web_key=photo.web_key, thumb_key=photo.thumb_key, width=photo.width, height=photo.height, size_bytes=photo.size_bytes, sha256="", taken_at=photo.taken_at, camera_taken_at=photo.camera_taken_at, status="done")
        db.add(upload)
        db.flush()
        db.execute(update(Face).where(Face.photo_id == photo.id).values(photo_id=None, upload_id=upload.id))
        db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=None, upload_id=upload.id))
        upload_id = upload.id
    db.execute(update(Face).where(Face.upload_id == upload_id, Face.dog_id == photo.dog_id).values(dog_id=None, predicted_dog_id=None, confirmed=False, checked_at=now, not_dogs=ids, group_key=Face.id))
    db.delete(photo)
    db.flush()
    upload = db.get(Upload, upload_id)
    if not db.scalar(select(Face.id).where(Face.upload_id == upload_id)) and not db.scalar(select(Photo.id).where(Photo.upload_id == upload_id)):
        upload.status = "no_dog"
    log_change(request, db, "swipe", [token])
    db.commit()
    return JSONResponse({"ok": True, "undo": token})


@app.post("/cleanup/finish", dependencies=[Depends(require_staff)])
def swipe_finish(dogs: list[int] = Form([]), since: int = Form(0), db: Session = Depends(get_db)):
    pair = cleanup_pair(dogs, db)
    ids = [dog.id for dog in pair]
    started = datetime.fromtimestamp(since, UTC)
    faces = db.scalars(select(Face).where(Face.dog_id.in_(ids), Face.review.is_(False))).all()
    truth = [face for face in faces if face.checked_at and face.checked_at >= started]
    examples = {dog_id: [np.frombuffer(face.vector, dtype=np.float32) for face in faces if face.confirmed and face.dog_id == dog_id] for dog_id in ids}
    if not all(examples.values()):
        return RedirectResponse(f"/cleanup/swipe?dogs={ids[0]}&dogs={ids[1]}&need=1", status_code=303)
    examples = {dog_id: np.stack(vectors) for dog_id, vectors in examples.items()}
    moved = 0
    for face in [face for face in faces if not face.confirmed]:
        vector = np.frombuffer(face.vector, dtype=np.float32)
        scores = {dog_id: float(np.sort(examples[dog_id] @ vector)[-3:].mean()) for dog_id in ids}
        target = max(scores, key=scores.get)
        if target == face.dog_id:
            continue
        move_face(face, target, db)
        face.confirmed, face.predicted_dog_id = False, target
        db.commit()
        moved += 1
    start_recognizer()
    return RedirectResponse(f"/cleanup?moved={moved}&checked={len(truth)}", status_code=303)


@app.post("/cleanup/resort", dependencies=[Depends(require_staff)])
def cleanup_resort(next: str = Form("/cleanup")):
    start_recognizer()
    return RedirectResponse((next if next.startswith("/") and not next.startswith("//") else "/cleanup") + ("&" if "?" in next else "?") + "started=1", status_code=303)


@app.get("/inbox", dependencies=[Depends(require_staff)])
def inbox_page(request: Request, db: Session = Depends(get_db)):
    pending = db.scalar(select(func.count(Upload.id)).where(Upload.status == "pending"))
    return templates.TemplateResponse(request, "inbox.html", {"pending": pending, "max_mb": 60})


def note_upload(db: Session, batch: str, upload_id, filename: str, event: str, detail: str = "", person: str = ""):
    db.add(UploadEvent(batch=batch, upload_id=upload_id, filename=filename[:255], event=event, detail=detail, person=person))
    print(f"upload batch={batch or '-'} file={filename!r} upload={upload_id or '-'} event={event} {detail}".rstrip(), flush=True)


def store_upload(upload_file: UploadFile, status: str, db: Session, batch: str = "", person: str = "", old: bool = False):
    filename = Path(upload_file.filename or "photo.jpg").name
    data = upload_file.file.read()
    digest = hashlib.sha256(data).hexdigest()
    existing = db.scalar(select(Upload).where(Upload.sha256 == digest))
    if existing:
        state = f"archived as {ARCHIVE_REASONS.get(existing.archive_reason, existing.archive_reason).lower()}" if existing.archived_at else existing.status
        note_upload(db, batch, existing.id, filename, "duplicate", f"same file as photo #{existing.id} ({existing.filename}, uploaded {existing.created_at.astimezone(LOCAL_TZ):%b %d %H:%M}, {state}); not saved again", person)
        db.commit()
        return existing, False
    try:
        width, height, variants, taken = render_variants(data)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        note_upload(db, batch, None, filename, "unreadable", f"{len(data)} bytes, {str(error).split(' <')[0]}", person)
        db.commit()
        raise HTTPException(status_code=400, detail=f"{upload_file.filename} is not a photo we can read")
    stem = uuid4().hex
    upload = Upload(
        filename=filename,
        content_type=upload_file.content_type or "image/jpeg",
        original_key=f"originals/inbox/{stem}{Path(filename).suffix.lower() or '.jpg'}",
        web_key=f"web/inbox/{stem}.jpg",
        thumb_key=f"thumbs/inbox/{stem}.jpg",
        width=width,
        height=height,
        size_bytes=len(data),
        sha256=digest,
        taken_at=trusted_date(taken),
        camera_taken_at=taken,
        status=status,
        old_import=old,
    )
    try:
        storage.put(upload.original_key, data, upload.content_type)
        storage.put(upload.web_key, variants["web"], "image/jpeg")
        storage.put(upload.thumb_key, variants["thumb"], "image/jpeg")
    except Exception as error:
        db.rollback()
        note_upload(db, batch, None, filename, "failed", f"could not store the file: {error}", person)
        db.commit()
        raise
    db.add(upload)
    db.flush()
    note_upload(db, batch, upload.id, filename, "saved", f"{width}x{height}, {len(data) // 1024} KB, taken {taken.astimezone(LOCAL_TZ):%b %d %H:%M}" if taken else f"{width}x{height}, {len(data) // 1024} KB, no camera date", person)
    db.commit()
    return upload, True


def upload_batch(request: Request, batch: str):
    return re.sub(r"[^A-Za-z0-9 :._-]", "", batch)[:60] or f"{datetime.now(LOCAL_TZ):%Y-%m-%d %H}h {actor(request)}"


@app.post("/inbox", dependencies=[Depends(require_staff)])
def inbox_upload(request: Request, files: list[UploadFile], batch: str = Form(""), index: int = Form(0), total: int = Form(0), old: str = Form(""), db: Session = Depends(get_db)):
    batch, person = upload_batch(request, batch), actor(request)
    if index == 1 and not db.scalar(select(UploadEvent.id).where(UploadEvent.batch == batch, UploadEvent.event == "started")):
        note_upload(db, batch, None, "", "started", f"{total} photo{'' if total == 1 else 's'} chosen", person)
        db.commit()
    results = [store_upload(upload_file, "pending", db, batch, person, old == "1") for upload_file in files]
    added = sum(new for _, new in results)
    return JSONResponse({"added": added, "duplicates": len(files) - added, "of": [upload.id for upload, new in results if not new], "batch": batch})


@app.post("/inbox/check", dependencies=[Depends(require_staff)])
def inbox_check(request: Request, sha256: str = Form(""), filename: str = Form(""), batch: str = Form(""), index: int = Form(0), total: int = Form(0), db: Session = Depends(get_db)):
    batch, person = upload_batch(request, batch), actor(request)
    if index == 1:
        note_upload(db, batch, None, "", "started", f"{total} photo{'' if total == 1 else 's'} chosen", person)
    existing = db.scalar(select(Upload).where(Upload.sha256 == sha256.strip().lower())) if re.fullmatch(r"[0-9a-fA-F]{64}", sha256.strip()) else None
    if existing:
        state = f"archived as {ARCHIVE_REASONS.get(existing.archive_reason, existing.archive_reason).lower()}" if existing.archived_at else existing.status
        note_upload(db, batch, existing.id, Path(filename or "photo.jpg").name, "duplicate", f"same file as photo #{existing.id} ({existing.filename}, uploaded {existing.created_at.astimezone(LOCAL_TZ):%b %d %H:%M}, {state}); skipped before sending", person)
    db.commit()
    return {"exists": bool(existing), "of": existing.id if existing else None, "batch": batch}


@app.post("/inbox/stopped", dependencies=[Depends(require_staff)])
def inbox_stopped(request: Request, batch: str = Form(""), done: int = Form(0), total: int = Form(0), db: Session = Depends(get_db)):
    note_upload(db, upload_batch(request, batch), None, "", "interrupted", f"the page was closed or left after {done} of {total} photos", actor(request))
    db.commit()
    return {"ok": True}


UPLOAD_OUTCOMES = {
    "saved": ("Waiting for the recognizer", ""),
    "duplicate": ("Already in the gallery, skipped", "attention"),
    "unreadable": ("Not a photo it can read", "negative"),
    "failed": ("Upload failed", "negative"),
    "recognized": ("Put on the dog's page", "positive"),
    "swipe": ("Waiting in the swipe", "attention"),
    "unnamed": ("Waiting for a name", "attention"),
    "group": ("Group photo", ""),
    "no_dog": ("No dog found", ""),
    "other_photos": ("Moved to Other photos", ""),
    "background": ("In Backgrounds", "positive"),
    "look_alike": ("Archived as a look-alike", "attention"),
    "blurry": ("Archived as out of focus", "attention"),
    "archived": ("Archived", "attention"),
    "restored": ("Restored", ""),
    "error": ("Recognizer error", "negative"),
}


def upload_batches(db: Session, limit: int = 40):
    rows = db.execute(select(UploadEvent.batch, func.min(UploadEvent.created_at), func.max(UploadEvent.created_at), func.max(UploadEvent.person)).where(UploadEvent.batch != "").group_by(UploadEvent.batch).order_by(func.max(UploadEvent.created_at).desc()).limit(limit)).all()
    return [batch_summary(db, batch, first, last, person) for batch, first, last, person in rows]


def batch_summary(db: Session, batch: str, first=None, last=None, person: str = ""):
    events = db.scalars(select(UploadEvent).where(UploadEvent.batch == batch).order_by(UploadEvent.id)).all()
    ids = {event.upload_id for event in events if event.upload_id}
    later = db.scalars(select(UploadEvent).where(UploadEvent.upload_id.in_(ids or {-1}), UploadEvent.batch != batch, UploadEvent.event != "duplicate").order_by(UploadEvent.id)).all()
    uploads = {upload.id: upload for upload in db.scalars(select(Upload).where(Upload.id.in_(ids or {-1})))}
    photos, order = {}, []
    for event in events:
        if event.event in ("started", "finished", "interrupted"):
            continue
        key = (event.upload_id, event.filename) if event.event == "duplicate" or not event.upload_id else event.upload_id
        if key not in photos:
            photos[key] = {"upload": uploads.get(event.upload_id), "filename": event.filename, "events": [], "duplicate": event.event == "duplicate"}
            order.append(key)
        photos[key]["events"].append(event)
    for event in later:
        if event.upload_id in photos and event.created_at >= photos[event.upload_id]["events"][0].created_at:
            photos[event.upload_id]["events"].append(event)
    items = []
    for key in order:
        photo = photos[key]
        photo["events"].sort(key=lambda event: event.created_at)
        outcome = "duplicate" if photo["duplicate"] else photo["events"][-1].event
        if outcome == "saved" and photo["upload"] and photo["upload"].status != "pending":
            outcome = {"done": "recognized", "no_dog": "no_dog", "kept": "other_photos"}.get(photo["upload"].status, outcome)
        photo["outcome"] = outcome
        items.append(photo)
    started = [event for event in events if event.event == "started"]
    chosen = sum(int(event.detail.split()[0]) for event in started if event.detail.split()[0].isdigit())
    counts = {}
    for item in items:
        counts[item["outcome"]] = counts.get(item["outcome"], 0) + 1
    stopped = [event for event in events if event.event == "interrupted"]
    finished = [event for event in events if event.event == "finished"]
    last = last or (events[-1].created_at if events else None)
    state = "interrupted" if stopped and not finished else "finished" if finished else "uploading" if last and datetime.now(UTC) - last < timedelta(minutes=5) else "stopped" if chosen and len(items) < chosen else "done"
    return {"batch": batch, "first": first or (events[0].created_at if events else None), "last": last, "person": person or next((event.person for event in events if event.person), ""), "chosen": chosen, "photos": items, "counts": counts, "state": state, "stopped": stopped, "finished": finished}


@app.get("/uploads", dependencies=[Depends(require_staff)])
def upload_log(request: Request, batch: str = "", db: Session = Depends(get_db)):
    if batch:
        return templates.TemplateResponse(request, "upload_batch.html", {"summary": batch_summary(db, batch), "outcomes": UPLOAD_OUTCOMES})
    return templates.TemplateResponse(request, "upload_log.html", {"batches": upload_batches(db), "outcomes": UPLOAD_OUTCOMES})


@app.post("/inbox/process", dependencies=[Depends(require_staff)])
def inbox_process(request: Request, next: str = Form("/unnamed"), batch: str = Form(""), sent: int = Form(0), failed: int = Form(0), lost: str = Form(""), db: Session = Depends(get_db)):
    if batch:
        note_upload(db, upload_batch(request, batch), None, "", "finished", f"browser sent {sent}, {failed} could not be sent" + (f" after retrying: {lost[:1500]}" if lost else ""), actor(request))
        db.commit()
    start_recognizer()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)


@app.get("/unnamed", dependencies=[Depends(require_staff)])
def unnamed_page(request: Request, db: Session = Depends(get_db)):
    pending = db.scalar(select(func.count(Upload.id)).where(Upload.status == "pending"))
    no_dog = db.scalars(select(Upload).where(Upload.status == "no_dog", Upload.archived_at.is_(None)).order_by(Upload.id.desc())).all()
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.present.desc(), Dog.name)).all()
    learning = db.execute(select(
        func.count(Face.id).filter(Face.dog_id.is_not(None)).label("examples"),
        func.count(Face.dog_id.distinct()).label("dogs"),
        func.count(Face.id).filter(Face.predicted_dog_id.is_not(None)).label("guessed"),
        func.count(Face.id).filter(Face.predicted_dog_id.is_not(None), Face.dog_id.is_distinct_from(Face.predicted_dog_id), Face.group_key.is_distinct_from(-1)).label("corrected"),
        func.count(Face.id).filter(Face.predicted_dog_id.is_(None), Face.upload_id.is_not(None), Face.confirmed.is_(True)).label("named"),
    )).one()
    settings = {row.name: row for row in db.scalars(select(RecognizerSetting))}
    return templates.TemplateResponse(request, "unnamed.html", {"groups": unnamed_groups(db), "no_dog": no_dog, "pending": pending, "dogs": dogs, "sections": section_names(db), "learning": learning, "settings": settings})


@app.get("/unnamed/review", dependencies=[Depends(require_staff)])
def review_unnamed(request: Request, at: int = 0, db: Session = Depends(get_db)):
    groups = unnamed_groups(db)
    no_dog = db.scalars(select(Upload).where(Upload.status == "no_dog", Upload.archived_at.is_(None)).order_by(Upload.id.desc())).all()
    total = len(groups) + len(no_dog)
    at = min(max(at, 0), max(total - 1, 0))
    item = None
    if at < len(groups):
        group_key, uploads = groups[at]
        faces = db.scalars(select(Face).where(Face.group_key == group_key, Face.dog_id.is_(None)).order_by(Face.id)).all()
        face = max(faces, key=lambda each: (each.box[2] - each.box[0]) * (each.box[3] - each.box[1]) if each.box and len(each.box) == 4 else 0.0)
        others = db.scalars(select(Dog).join(Face, Face.dog_id == Dog.id).where(Face.upload_id == face.upload_id).distinct()).all()
        scores, stays = {}, {}
        for each in faces:
            for dog_id, score in likely_dogs(each, db, stays):
                scores[dog_id] = max(scores.get(dog_id, 0.0), score)
        best = [dog_id for dog_id in sorted(scores, key=lambda dog_id: -scores[dog_id]) if dog_id not in {dog.id for dog in others}][:3]
        found = {dog.id: dog for dog in db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.id.in_(best or [-1])))}
        item = {"kind": "group", "key": group_key, "upload": face.upload, "box": face.box, "uploads": [upload for upload in uploads.values() if upload.id != face.upload_id], "others": others, "best": [found[dog_id] for dog_id in best if dog_id in found], "few": barely_known(face, set(best) | {dog.id for dog in others}, db, stays)}
    elif total:
        upload = no_dog[at - len(groups)]
        item = {"kind": "photo", "upload": upload, "box": None, "uploads": [], "others": [], "best": [], "few": []}
    return templates.TemplateResponse(request, "review.html", {"item": item, "at": at, "total": total, "groups": len(groups), "dogs": dog_choices(db), "sections": section_names(db), "next": f"/unnamed/review?at={at}"})


@app.post("/unnamed/{group_key}/archive", dependencies=[Depends(require_staff)])
def archive_group(group_key: int, next: str = Form("/unnamed"), db: Session = Depends(get_db)):
    for face in db.scalars(select(Face).where(Face.group_key == group_key, Face.dog_id.is_(None))).all():
        if not face.upload or db.scalar(select(Photo.id).where(Photo.upload_id == face.upload_id)):
            face.group_key = -1
        elif not face.upload.archived_at:
            archive_upload(face.upload, "hard", db)
    db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)


@app.post("/uploads/{upload_id}/archive", dependencies=[Depends(require_staff)])
def archive_unsorted(upload_id: int, next: str = Form("/unnamed"), db: Session = Depends(get_db)):
    upload = db.get(Upload, upload_id)
    if upload and not upload.archived_at:
        archive_upload(upload, "by_hand", db)
        db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)


@app.post("/unnamed/{group_key}/name", dependencies=[Depends(require_staff)])
def name_group(group_key: int, dog_id: str = Form(""), new_name: str = Form(""), section: str = Form(""), next: str = Form("/unnamed"), db: Session = Depends(get_db)):
    faces = db.scalars(select(Face).where(Face.group_key == group_key, Face.dog_id.is_(None))).all()
    dog = db.get(Dog, int(dog_id)) if dog_id.isdigit() else None
    if not dog and new_name.strip():
        dog = Dog(name=new_name.strip()[:120], section=section if section in section_names(db) else "", share_token=secrets.token_urlsafe(16), arrival=date.today())
        db.add(dog)
        db.flush()
    if not dog or not faces:
        return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)
    for face in faces:
        face.dog_id = dog.id
        face.group_key = None
        face.confirmed = True
        link_photo(face.upload, dog.id, db)
    db.commit()
    start_recognizer()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)


@app.post("/unnamed/{group_key}/skip", dependencies=[Depends(require_staff)])
def skip_group(request: Request, group_key: int, keep: str = Form("yes"), next: str = Form("/unnamed"), db: Session = Depends(get_db)):
    if keep != "yes" and not request.session.get("admin"):
        raise HTTPException(status_code=403)
    faces = db.scalars(select(Face).where(Face.group_key == group_key, Face.dog_id.is_(None))).all()
    uploads = {face.upload_id: face.upload for face in faces if face.upload}
    for face in faces:
        face.group_key = -1
    db.flush()
    for upload in uploads.values():
        if not db.scalar(select(Face.id).where(Face.upload_id == upload.id, Face.dog_id.is_(None), Face.group_key > 0)):
            set_aside(upload, keep == "yes", db)
    db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)


@app.post("/uploads/{upload_id}/skip", dependencies=[Depends(require_staff)])
def skip_upload(request: Request, upload_id: int, keep: str = Form("yes"), next: str = Form("/unnamed"), db: Session = Depends(get_db)):
    if keep != "yes" and not request.session.get("admin"):
        raise HTTPException(status_code=403)
    upload = db.get(Upload, upload_id)
    if upload:
        set_aside(upload, keep == "yes", db)
        db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)


@app.post("/photos/{photo_id}/skip", dependencies=[Depends(require_staff)])
def skip_photo(request: Request, photo_id: int, keep: str = Form("yes"), db: Session = Depends(get_db)):
    if keep != "yes" and not request.session.get("admin"):
        raise HTTPException(status_code=403)
    photo = get_photo(photo_id, db)
    dog_id = photo.dog_id
    if keep != "yes":
        remove_photo(photo, db)
    elif photo.upload_id:
        db.execute(update(Face).where(Face.upload_id == photo.upload_id, Face.dog_id == dog_id).values(dog_id=None, group_key=-1, confirmed=False))
        upload = db.get(Upload, photo.upload_id)
        db.delete(photo)
        db.flush()
        set_aside(upload, True, db)
    else:
        db.execute(delete(Face).where(Face.photo_id == photo.id))
        db.add(Upload(filename=photo.filename, content_type=photo.content_type, original_key=photo.original_key, web_key=photo.web_key, thumb_key=photo.thumb_key, width=photo.width, height=photo.height, size_bytes=photo.size_bytes, sha256="", taken_at=photo.taken_at, camera_taken_at=photo.camera_taken_at, status="kept"))
        db.delete(photo)
    if db.scalar(select(Dog.cover_photo_id).where(Dog.id == dog_id)) == photo_id:
        db.execute(update(Dog).where(Dog.id == dog_id).values(cover_photo_id=None))
    db.commit()
    return RedirectResponse(f"/dogs/{dog_id}", status_code=303)


@app.post("/uploads/{upload_id}/assign", dependencies=[Depends(require_staff)])
def assign_upload(upload_id: int, dog_id: str = Form(""), next: str = Form("/unnamed"), db: Session = Depends(get_db)):
    upload = db.get(Upload, upload_id)
    if upload and dog_id.isdigit() and db.get(Dog, int(dog_id)):
        link_photo(upload, int(dog_id), db)
        upload.status = "assigned"
        db.commit()
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/unnamed", status_code=303)


@app.get("/p/{token}")
def owner_gallery(request: Request, token: str, db: Session = Depends(get_db)):
    dog = db.scalar(select(Dog).where(Dog.share_token == token).options(selectinload(Dog.photos)))
    if not dog:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(request, "owner.html", {"dog": dog, "public": True})


def get_album(request: Request, album_id: int, db: Session, manage: bool = False):
    album = db.get(Album, album_id)
    if not album:
        raise HTTPException(status_code=404)
    if manage and not can_manage(request, album):
        raise HTTPException(status_code=403)
    return album


def can_manage(request: Request, album: Album):
    return bool(request.session.get("admin")) or (bool(request.session.get("staff")) and album.created_by == request.session.get("person", ""))


def album_share(request: Request, album: Album):
    link = f"{PUBLIC_URL or str(request.base_url).rstrip('/')}/a/{album.share_token}"
    return {"link": link, "whatsapp": f"https://wa.me/?text={quote(f'{album.name}, photos from Happy Tails: {link}')}"}


def add_to_album(album: Album, upload_id: int | None, photo_id: int | None, person: str):
    if any(item.upload_id == upload_id and item.photo_id == photo_id for item in album.items):
        return
    album.items.append(AlbumItem(upload_id=upload_id, photo_id=photo_id, position=max((item.position for item in album.items), default=0) + 1, added_by=person))


@app.get("/photos", dependencies=[Depends(require_viewer)])
def all_photos(request: Request, page: int = 1, dog: int | None = None, db: Session = Depends(get_db)):
    page = max(page, 1)
    moment = func.coalesce(Upload.taken_at, Upload.created_at)
    shown = [Upload.archived_at.is_(None), func.coalesce(Upload.people, 0) == 0]
    chosen = db.get(Dog, dog) if dog else None
    if chosen:
        shown.append(Upload.id.in_(select(Photo.upload_id).where(Photo.dog_id == chosen.id, Photo.archived_at.is_(None))))
    total = db.scalar(select(func.count(Upload.id)).where(*shown))
    uploads = db.scalars(select(Upload).where(*shown).order_by(moment.desc(), Upload.id.desc()).offset((page - 1) * PHOTOS_PER_PAGE).limit(PHOTOS_PER_PAGE)).all()
    loose_filter = [Photo.upload_id.is_(None), Photo.archived_at.is_(None), func.coalesce(Photo.people, 0) == 0] + ([Photo.dog_id == chosen.id] if chosen else [])
    loose = db.scalars(select(Photo).options(selectinload(Photo.dog)).where(*loose_filter).order_by(func.coalesce(Photo.taken_at, Photo.created_at).desc())).all() if page == 1 else []
    names = {}
    for row in db.execute(text("SELECT p.upload_id, d.name FROM dog_photos p JOIN dogs d ON d.id = p.dog_id WHERE p.upload_id = ANY(:ids) AND p.archived_at IS NULL ORDER BY p.id"), {"ids": [upload.id for upload in uploads] or [-1]}):
        names.setdefault(row.upload_id, []).append(row.name)
    for upload in uploads:
        upload.names = ", ".join(dict.fromkeys(names.get(upload.id, [])))
    for photo in loose:
        photo.names = photo.dog.name
    photos = sorted([*uploads, *loose], key=lambda photo: photo.when, reverse=True)
    chips = db.execute(text("SELECT d.id, d.name, count(DISTINCT coalesce(p.upload_id, -p.id)) AS photos FROM dogs d JOIN dog_photos p ON p.dog_id = d.id AND p.archived_at IS NULL LEFT JOIN uploads u ON u.id = p.upload_id WHERE coalesce(u.people, p.people, 0) = 0 AND u.archived_at IS NULL GROUP BY d.id, d.name HAVING count(*) > 0 ORDER BY bool_or(d.present) DESC, lower(d.name)")).all()
    hidden = db.scalar(select(func.count(Photo.id)).where(Photo.dog_id == chosen.id, Photo.archived_at.is_(None), Photo.quality_hidden_at.is_not(None))) if chosen else 0
    return templates.TemplateResponse(request, "all_photos.html", {"dog": SimpleNamespace(name=chosen.name if chosen else "Happy Tails", photos=photos), "chosen": chosen, "chips": chips, "hidden": hidden, "public": True, "everyone": dog_choices(db) if request.session.get("admin") or request.session.get("staff") else [], "total": total + len(loose), "page": page, "more": page * PHOTOS_PER_PAGE < total})


@app.get("/notices", dependencies=[Depends(require_staff)])
def notices(db: Session = Depends(get_db)):
    pending = db.scalar(select(func.count(Upload.id)).where(Upload.status == "pending"))
    unnamed = len(unnamed_groups(db)) + db.scalar(select(func.count(Upload.id)).where(Upload.status == "no_dog", Upload.archived_at.is_(None)))
    asking = db.scalar(select(func.count(Face.id)).join(Upload, Upload.id == Face.upload_id).where(Face.dog_id.is_(None), Face.group_key.is_(None), Upload.archived_at.is_(None), func.cardinality(Face.candidates) == 2))
    first, second = func.least(Face.candidates[1], Face.candidates[2]), func.greatest(Face.candidates[1], Face.candidates[2])
    top = db.execute(select(first, second, func.count(Face.id)).join(Upload, Upload.id == Face.upload_id).where(Face.dog_id.is_(None), Face.group_key.is_(None), Upload.archived_at.is_(None), func.cardinality(Face.candidates) == 2).group_by(first, second).order_by(func.count(Face.id).desc()).limit(1)).first()
    swipe_pair = {"dogs": [db.get(Dog, top[0]), db.get(Dog, top[1])], "count": top[2]} if top and top[2] >= SWIPE_PAIR_MIN and db.get(Dog, top[0]) and db.get(Dog, top[1]) else None
    items = []
    if asking:
        items.append({"title": f"{asking} photo{'' if asking == 1 else 's'} need a quick swipe", "text": "The app has it down to two dogs.", "href": "/sort"})
    if swipe_pair:
        items.append({"title": f"{swipe_pair['dogs'][0].name} and {swipe_pair['dogs'][1].name}: {swipe_pair['count']} photos to tell apart", "text": "About 20 answers teach the app the difference.", "href": f"/sort?pair={swipe_pair['dogs'][0].id}-{swipe_pair['dogs'][1].id}"})
    for entry in mixed_pairs(db)[:1]:
        items.append({"title": f"{entry['dogs'][0].name} and {entry['dogs'][1].name} get mixed up", "text": "Help the app tell them apart with a quick swipe.", "href": f"/cleanup/swipe?dogs={entry['dogs'][0].id}&dogs={entry['dogs'][1].id}"})
    if unnamed:
        items.append({"title": f"{unnamed} waiting for a name", "text": "Go through them one by one.", "href": "/unnamed" if pending else "/unnamed/review"})
    if pending:
        items.append({"title": f"{pending} photo{'' if pending == 1 else 's'} being sorted", "text": "The app is still working on these.", "href": "/unnamed"})
    return JSONResponse({"items": items})


def set_like(request: Request, db: Session, upload_id: int | None, photo_id: int | None, on: bool):
    person, role = request.session.get("person", ""), request.session.get("role") or ("owner" if request.session.get("admin") else "")
    image = {"upload": upload_id, "photo": None if upload_id else photo_id}
    same = "coalesce(upload_id, 0) = coalesce(CAST(:upload AS INTEGER), 0) AND coalesce(photo_id, 0) = coalesce(CAST(:photo AS INTEGER), 0)"
    if on:
        db.execute(text("INSERT INTO photo_likes (upload_id, photo_id, person, role) VALUES (:upload, :photo, :person, :role) ON CONFLICT DO NOTHING"), {**image, "person": person, "role": role})
    else:
        db.execute(text(f"DELETE FROM photo_likes WHERE {same} AND person = ANY(:people)"), {**image, "people": [person, "Earlier likes"] if role in LIKE_PRIORITY_ROLES else [person]})
    preferred = bool(db.scalar(text(f"SELECT count(*) FROM photo_likes WHERE {same} AND role = ANY(:roles)"), {**image, "roles": LIKE_PRIORITY_ROLES}))
    if upload_id:
        db.execute(update(Upload).where(Upload.id == upload_id).values(liked=preferred))
        db.execute(update(Photo).where(Photo.upload_id == upload_id).values(liked=preferred))
    else:
        db.execute(update(Photo).where(Photo.id == photo_id).values(liked=preferred))
    if on:
        db.execute(update(Photo).where(Photo.upload_id == upload_id if upload_id else Photo.id == photo_id, Photo.quality_hidden_at.is_not(None)).values(quality_hidden_at=None, quality_reason="liked"))
    return db.scalars(text(f"SELECT person FROM photo_likes WHERE {same} AND person <> 'Earlier likes' ORDER BY created_at"), image).all()


def like_map():
    with engine.connect() as conn:
        found = conn.execute(text("SELECT upload_id, photo_id, person FROM photo_likes WHERE person <> 'Earlier likes' ORDER BY created_at")).all()
    likes = {}
    for row in found:
        likes.setdefault(("upload", row.upload_id) if row.upload_id else ("photo", row.photo_id), []).append(row.person)
    return likes


templates.env.globals["like_map"] = like_map


@app.post("/flags", dependencies=[Depends(require_staff)])
def set_flag(request: Request, ref: str = Form(...), name: str = Form(...), value: str = Form(""), db: Session = Depends(get_db)):
    kind, _, number = ref.partition(":")
    image = db.get(Photo if kind == "photo" else Upload, int(number)) if kind in ("photo", "upload") and number.isdigit() and name in ("liked", "public", "background") else None
    if not image or name == "background" and kind == "photo":
        raise HTTPException(status_code=404)
    upload_id = image.upload_id if kind == "photo" else image.id
    if name == "liked":
        likes = set_like(request, db, upload_id, image.id, value == "1")
        db.commit()
        return JSONResponse({"ok": True, "liked": value == "1", "likes": likes})
    if name == "background":
        set_background(request, image, value == "1")
    elif upload_id:
        db.execute(update(Upload).where(Upload.id == upload_id).values({name: value == "1"}))
        db.execute(update(Photo).where(Photo.upload_id == upload_id).values({name: value == "1"}))
    else:
        setattr(image, name, value == "1")
    db.commit()
    return JSONResponse({"ok": True, name: value == "1"})


def public_images(db: Session):
    moment = func.coalesce(Upload.taken_at, Upload.created_at)
    uploads = db.scalars(select(Upload).where(Upload.public.is_(True), Upload.archived_at.is_(None)).order_by(moment.desc(), Upload.id.desc())).all()
    loose = db.scalars(select(Photo).options(selectinload(Photo.dog)).where(Photo.public.is_(True), Photo.upload_id.is_(None), Photo.archived_at.is_(None))).all()
    names = {}
    for upload_id, name in db.execute(select(Photo.upload_id, Dog.name).join(Dog, Dog.id == Photo.dog_id).where(Photo.upload_id.in_([upload.id for upload in uploads] or [-1])).order_by(Dog.name)):
        names.setdefault(upload_id, []).append(name)
    for upload in uploads:
        upload.names = ", ".join(names.get(upload.id, []))
    for photo in loose:
        photo.names = photo.dog.name
    return sorted([*uploads, *loose], key=lambda image: image.when, reverse=True)


@app.get("/public")
def public_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "public_photos.html", {"dog": SimpleNamespace(name="Happy Tails", photos=public_images(db)), "public": True})


@app.get("/public.json")
def public_feed(db: Session = Depends(get_db)):
    images = public_images(db)
    return JSONResponse({"photos": [{"ref": f"{'photo' if isinstance(image, Photo) else 'upload'}:{image.id}", "dogs": image.names, "day": image.when.astimezone(LOCAL_TZ).date().isoformat(), "web_url": storage.url(image.web_key), "thumb_url": storage.url(image.thumb_key), "width": image.width, "height": image.height} for image in images]}, headers={"Access-Control-Allow-Origin": "*"})


@app.get("/albums/choices", dependencies=[Depends(require_staff)])
def album_choices(request: Request, db: Session = Depends(get_db)):
    query = select(Album).order_by(Album.created_at.desc())
    albums = db.scalars(query if request.session.get("admin") else query.where(Album.created_by == request.session.get("person", ""))).all()
    return JSONResponse([{"id": album.id, "name": album.name} for album in albums])


@app.post("/albums/collect", dependencies=[Depends(require_staff)])
def collect_photo(request: Request, ref: str = Form(...), album_id: str = Form(""), new_name: str = Form(""), db: Session = Depends(get_db)):
    kind, _, number = ref.partition(":")
    image = db.get(Photo if kind == "photo" else Upload, int(number)) if kind in ("photo", "upload") and number.isdigit() else None
    if not image:
        raise HTTPException(status_code=404)
    person = request.session.get("person", "")
    if album_id.isdigit():
        album = get_album(request, int(album_id), db, manage=True)
    elif new_name.strip():
        album = Album(name=new_name.strip()[:160], share_token=secrets.token_urlsafe(16), created_by=person)
        db.add(album)
    else:
        raise HTTPException(status_code=400)
    upload_id = image.upload_id if kind == "photo" else image.id
    count = len(album.items)
    add_to_album(album, upload_id, None if upload_id else image.id, person)
    db.commit()
    return JSONResponse({"id": album.id, "name": album.name, "added": len(album.items) > count})


def sync_device(request: Request, db: Session):
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    device = db.scalar(select(SyncDevice).where(SyncDevice.token_hash == hashlib.sha256(token.encode()).hexdigest())) if token else None
    if not device:
        raise HTTPException(status_code=401)
    return device


@app.get("/sync", dependencies=[Depends(require_admin)])
def sync_page(request: Request, db: Session = Depends(get_db)):
    devices = db.scalars(select(SyncDevice).order_by(SyncDevice.created_at)).all()
    return templates.TemplateResponse(request, "sync.html", {"devices": devices, "modes": SYNC_MODES, "base": PUBLIC_URL or str(request.base_url).rstrip("/"), "new": None})


@app.post("/sync", dependencies=[Depends(require_admin)])
def sync_add(request: Request, name: str = Form(...), mode: str = Form("keep"), db: Session = Depends(get_db)):
    token = secrets.token_urlsafe(24)
    device = SyncDevice(name=name.strip()[:80] or "Mac", token_hash=hashlib.sha256(token.encode()).hexdigest(), mode=mode if mode in SYNC_MODES else "keep")
    db.add(device)
    db.commit()
    devices = db.scalars(select(SyncDevice).order_by(SyncDevice.created_at)).all()
    return templates.TemplateResponse(request, "sync.html", {"devices": devices, "modes": SYNC_MODES, "base": PUBLIC_URL or str(request.base_url).rstrip("/"), "new": {"device": device, "token": token}})


@app.post("/sync/{device_id}/mode", dependencies=[Depends(require_admin)])
def sync_mode(device_id: int, mode: str = Form(...), db: Session = Depends(get_db)):
    device = db.get(SyncDevice, device_id)
    if device and mode in SYNC_MODES:
        device.mode = mode
        db.commit()
    return RedirectResponse("/sync", status_code=303)


@app.post("/sync/{device_id}/remove", dependencies=[Depends(require_admin)])
def sync_remove(device_id: int, db: Session = Depends(get_db)):
    device = db.get(SyncDevice, device_id)
    if device:
        db.delete(device)
        db.commit()
    return RedirectResponse("/sync", status_code=303)


@app.get("/sync/manifest")
def sync_manifest(request: Request, layout: str = "", db: Session = Depends(get_db)):
    device = sync_device(request, db)
    device.last_seen_at = datetime.now(UTC)
    db.commit()
    dogs = db.scalars(select(Dog)).all()
    counts = {}
    for dog in dogs:
        counts[dog.name.strip().lower()] = counts.get(dog.name.strip().lower(), 0) + 1
    folders = {dog.id: (re.sub(r"[/:\\\x00-\x1f]+", " ", dog.name).strip(" .") or f"Dog {dog.id}") + (f" ({dog.id})" if counts[dog.name.strip().lower()] > 1 else "") for dog in dogs}
    lines = [f"mode\t{device.mode}"]
    if device.mode == "upload":
        device.last_seen_at = datetime.now(UTC)
        db.commit()
        return Response("mode\tupload\nend\t0\n", media_type="text/plain")
    if layout == "flat":
        unsorted = ~select(Photo.id).where(Photo.upload_id == Upload.id).exists()
        items = [("photo", photo) for photo in db.scalars(select(Photo).where(Photo.archived_at.is_(None)).order_by(Photo.id))]
        items += [("upload", upload) for upload in db.scalars(select(Upload).where(Upload.archived_at.is_(None), (Upload.status == "kept") | unsorted).order_by(Upload.id))]
        files = {}
        for kind, item in sorted(items, key=lambda pair: pair[1].when, reverse=True):
            key = hashlib.sha256(item.original_key.encode()).hexdigest()[:12]
            files.setdefault(key, f"{item.when.astimezone(LOCAL_TZ):%Y-%m-%d %H.%M.%S} {key}{(re.sub(r'[^.a-z0-9]', '', Path(item.filename).suffix.lower()) or '.jpg')}\t{kind}/{item.id}\t{item.size_bytes}")
        return Response("\n".join([f"mode\t{device.mode}\tflat", *files.values(), f"end\t{len(files)}"]) + "\n", media_type="text/plain")
    for photo in db.scalars(select(Photo).where(Photo.archived_at.is_(None))):
        lines.append(f"{folders[photo.dog_id]}/{photo.when.astimezone(LOCAL_TZ):%Y-%m-%d %H.%M.%S} {photo.id}{(re.sub(r'[^.a-z0-9]', '', Path(photo.filename).suffix.lower()) or '.jpg')}\tphoto/{photo.id}")
    for upload in db.scalars(select(Upload).where(Upload.status != "kept", Upload.archived_at.is_(None), ~select(Photo.id).where(Photo.upload_id == Upload.id).exists())):
        lines.append(f"Not sorted yet/{upload.when.astimezone(LOCAL_TZ):%Y-%m-%d %H.%M.%S} {upload.id}{(re.sub(r'[^.a-z0-9]', '', Path(upload.filename).suffix.lower()) or '.jpg')}\tupload/{upload.id}")
    for upload in db.scalars(select(Upload).where(Upload.status == "kept", Upload.archived_at.is_(None))):
        lines.append(f"Other photos/{upload.when.astimezone(LOCAL_TZ):%Y-%m-%d %H.%M.%S} {upload.id}{(re.sub(r'[^.a-z0-9]', '', Path(upload.filename).suffix.lower()) or '.jpg')}\tupload/{upload.id}")
    lines.append(f"end\t{len(lines) - 1}")
    return Response("\n".join(lines) + "\n", media_type="text/plain")


@app.get("/sync/file/{kind}/{item_id}")
def sync_file(request: Request, kind: str, item_id: int, db: Session = Depends(get_db)):
    sync_device(request, db)
    item = db.get(Photo if kind == "photo" else Upload, item_id) if kind in ("photo", "upload") else None
    if not item or item.archived_at:
        raise HTTPException(status_code=404)
    return Response(storage.url(item.original_key), media_type="text/plain")


@app.post("/sync/mode")
def sync_device_mode(request: Request, mode: str = Form(...), db: Session = Depends(get_db)):
    device = sync_device(request, db)
    if mode in SYNC_MODES:
        device.mode = mode
        db.commit()
    return {"mode": device.mode}


@app.post("/sync/upload")
def sync_upload(request: Request, file: UploadFile, db: Session = Depends(get_db)):
    device = sync_device(request, db)
    upload, added = store_upload(file, "pending", db, f"{datetime.now(LOCAL_TZ):%Y-%m-%d} Camera card {device.name}", device.name)
    return {"sha256": upload.sha256, "added": added}


@app.post("/sync/check")
def sync_check(request: Request, hashes: str = Form(""), db: Session = Depends(get_db)):
    sync_device(request, db).last_seen_at = datetime.now(UTC)
    db.commit()
    wanted = {value.strip().lower() for value in hashes.split() if re.fullmatch(r"[0-9a-fA-F]{64}", value.strip())}
    found = set(db.scalars(select(Upload.sha256).where(Upload.sha256.in_(wanted or {""}), Upload.size_bytes > 0))) if wanted else set()
    if db.scalar(select(func.count(Upload.id)).where(Upload.status == "pending")):
        start_recognizer()
    return Response("\n".join(sorted(found)) + "\n", media_type="text/plain")


@app.post("/sync/report")
def sync_report(request: Request, have: int = Form(0), failed: int = Form(0), db: Session = Depends(get_db)):
    device = sync_device(request, db)
    device.photos, device.failed, device.last_seen_at = have, failed, datetime.now(UTC)
    db.commit()
    return {"ok": True}


def require_studio(request: Request):
    sent = request.headers.get("authorization", "")
    if STUDIO_TOKEN and secrets.compare_digest(sent, f"Bearer {STUDIO_TOKEN}"):
        return
    with SessionLocal() as db:
        saved = setting("instagot_key_hash", db)
        if not saved or not sent.startswith("Bearer ") or not secrets.compare_digest(hashlib.sha256(sent[7:].encode()).hexdigest(), saved):
            raise HTTPException(status_code=401)
        used = db.get(AppSetting, "instagot_key_used") or AppSetting(name="instagot_key_used")
        now = datetime.now(UTC)
        if not used.value or now - datetime.fromisoformat(used.value) > timedelta(minutes=1):
            used.value = now.isoformat()
            db.merge(used)
            db.commit()


def require_photos(request: Request):
    sent = hashlib.sha256(request.headers.get("authorization", "").removeprefix("Bearer ").encode()).hexdigest()
    with SessionLocal() as db:
        for row in db.scalars(select(AppSetting).where(AppSetting.name.startswith("brand_key:"))):
            saved, now = json.loads(row.value), datetime.now(UTC)
            if secrets.compare_digest(sent, saved["hash"]):
                if not saved["used"] or now - datetime.fromisoformat(saved["used"]) > timedelta(minutes=1):
                    row.value = json.dumps({**saved, "used": now.isoformat()})
                    db.commit()
                return
    require_studio(request)


def instagot_page(request: Request, db: Session, key: str = "", brand: str = "", brand_key: str = ""):
    made, used = setting("instagot_key_at", db), setting("instagot_key_used", db)
    rows = db.scalars(select(AppSetting).where(AppSetting.name.startswith("brand_key:")).order_by(AppSetting.name)).all()
    return templates.TemplateResponse(request, "integrations.html", {
        "base": PUBLIC_URL or str(request.base_url).rstrip("/"), "key": key, "brand": brand, "brand_key": brand_key,
        "brands": [{"name": row.name.removeprefix("brand_key:"), "used": datetime.fromisoformat(saved["used"]) if saved["used"] else None} for row in rows for saved in [json.loads(row.value)]],
        "made": datetime.fromisoformat(made) if made else None, "used": datetime.fromisoformat(used) if used and made and used >= made else None,
    })


@app.get("/integrations", dependencies=[Depends(require_admin)])
def integrations(request: Request, db: Session = Depends(get_db)):
    return instagot_page(request, db)


@app.get("/integrations/status", dependencies=[Depends(require_admin)])
def integrations_status(db: Session = Depends(get_db)):
    made, used = setting("instagot_key_at", db), setting("instagot_key_used", db)
    return {"connected": bool(made and used and used >= made), "used": datetime.fromisoformat(used).astimezone(LOCAL_TZ).strftime("%b %-d at %-I:%M %p") if made and used and used >= made else None}


@app.post("/integrations/instagot", dependencies=[Depends(require_admin)])
def instagot_key(request: Request, action: str = Form("make"), db: Session = Depends(get_db)):
    for name in ("instagot_key_hash", "instagot_key_at", "instagot_key_used"):
        row = db.get(AppSetting, name)
        if row:
            db.delete(row)
    db.flush()
    key = ""
    if action == "make":
        key = "ht_" + secrets.token_urlsafe(32)
        db.add(AppSetting(name="instagot_key_hash", value=hashlib.sha256(key.encode()).hexdigest()))
        db.add(AppSetting(name="instagot_key_at", value=datetime.now(UTC).isoformat()))
    db.commit()
    return instagot_page(request, db, key)


@app.post("/integrations/brands", dependencies=[Depends(require_admin)])
def instagot_brand_key(request: Request, brand: str = Form(...), action: str = Form("make"), db: Session = Depends(get_db)):
    brand = " ".join(brand.split())[:30]
    if not brand:
        raise HTTPException(status_code=400)
    row = db.get(AppSetting, f"brand_key:{brand}")
    if row:
        db.delete(row)
        db.flush()
    key = ""
    if action == "make":
        key = "ht_" + secrets.token_urlsafe(32)
        db.add(AppSetting(name=f"brand_key:{brand}", value=json.dumps({"hash": hashlib.sha256(key.encode()).hexdigest(), "used": ""})))
    db.commit()
    return instagot_page(request, db, brand=brand, brand_key=key)


def photo_dogs(db: Session, upload_ids: list[int]):
    dogs, names, boxes = {}, {}, {}
    found = {}
    for row in db.execute(text("SELECT upload_id, dog_id, box FROM faces WHERE upload_id = ANY(:ids) AND dog_id IS NOT NULL AND cardinality(box) = 4"), {"ids": upload_ids or [-1]}):
        left, top, right, bottom = row.box
        if (row.upload_id, row.dog_id) not in found or (right - left) * (bottom - top) > found[(row.upload_id, row.dog_id)][0]:
            found[(row.upload_id, row.dog_id)] = ((right - left) * (bottom - top), [round(float(value), 4) for value in row.box])
    for row in db.execute(text("SELECT p.upload_id, p.dog_id, d.name FROM dog_photos p JOIN dogs d ON d.id = p.dog_id WHERE p.upload_id = ANY(:ids) AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL ORDER BY p.id"), {"ids": upload_ids or [-1]}):
        dogs.setdefault(row.upload_id, []).append(row.dog_id)
        names.setdefault(row.upload_id, []).append(row.name)
        boxes.setdefault(row.upload_id, []).append(found.get((row.upload_id, row.dog_id), (0, None))[1])
    return dogs, names, boxes


def web_size(image):
    scale = min(1.0, VARIANT_SIZES["web"] / max(image.width or 1, image.height or 1))
    return {"width": round((image.width or 0) * scale), "height": round((image.height or 0) * scale)}


@app.post("/api/send-email", dependencies=[Depends(require_studio)])
async def send_email(request: Request):
    data = await request.json()
    to = [address for address in data.get("to") or [] if isinstance(address, str) and "@" in address]
    if not to or not data.get("subject") or not data.get("html") or not os.getenv("RESEND_API_KEY") or not os.getenv("BRIEF_FROM"):
        raise HTTPException(status_code=400)
    payload = {"from": os.getenv("BRIEF_FROM"), "to": to, "subject": str(data["subject"])[:200], "html": str(data["html"]), "text": str(data.get("text") or "")}
    if data.get("reply_to"):
        payload["reply_to"] = str(data["reply_to"])
    sent = urllib.request.Request("https://api.resend.com/emails", method="POST", data=json.dumps(payload).encode(),
                                  headers={"Authorization": f"Bearer {os.getenv('RESEND_API_KEY')}", "Content-Type": "application/json", "User-Agent": "happy-tails-mail"})
    try:
        with urllib.request.urlopen(sent, timeout=30) as response:
            answer = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        print(f"send-email: Resend answered {error.code} {error.read()[:300]!r}", flush=True)
        raise HTTPException(status_code=502, detail=f"Resend answered {error.code}") from None
    print(f"send-email: sent to {len(to)} recipient(s) id={answer.get('id')}", flush=True)
    return {"ok": True, "id": answer.get("id")}


@app.get("/api/best-photos", dependencies=[Depends(require_photos)])
def best_photos(dog_id: int | None = None, limit: int = 24, since: str = "", db: Session = Depends(get_db)):
    query = select(Upload).where(Upload.archived_at.is_(None), Upload.appeal.is_not(None), Upload.appeal >= 0, Upload.background.is_not(True))
    if dog_id is not None:
        query = query.where(Upload.id.in_(select(Photo.upload_id).where(Photo.dog_id == dog_id, Photo.archived_at.is_(None), Photo.quality_hidden_at.is_(None))))
    if parse_date(since):
        query = query.where(func.coalesce(Upload.taken_at, Upload.created_at) >= datetime.combine(parse_date(since), datetime.min.time(), LOCAL_TZ))
    uploads = db.scalars(query.order_by(Upload.appeal.desc(), Upload.id.desc()).limit(min(max(limit, 1), 100))).all()
    dogs, names, boxes = photo_dogs(db, [upload.id for upload in uploads])
    return {"photos": [{"upload_id": upload.id, "dogs": dogs.get(upload.id, []), "dog_names": names.get(upload.id, []), "boxes": boxes.get(upload.id, []), **web_size(upload), "auto_fixed": bool(upload.fixed_at), "appeal": round(upload.appeal, 3), "scores": json.loads(upload.clip_scores or "{}"), "taken": upload.when.isoformat(), "liked": upload.liked, "preferred": upload.liked, "is_public": upload.public, "web_url": storage.url(upload.web_key), "full_url": storage.url(upload.original_key)} for upload in uploads]}


@app.get("/api/backgrounds", dependencies=[Depends(require_photos)])
def background_photos(limit: int = 100, offset: int = 0, orientation: str = "", db: Session = Depends(get_db)):
    query = select(Upload).where(Upload.background.is_(True), Upload.archived_at.is_(None))
    if orientation in ("landscape", "portrait"):
        query = query.where(Upload.width > Upload.height if orientation == "landscape" else Upload.height > Upload.width)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    uploads = db.scalars(query.order_by(Upload.liked.desc(), func.coalesce(Upload.taken_at, Upload.created_at).desc(), Upload.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 500))).all()
    return {"total": total, "photos": [{"upload_id": upload.id, **web_size(upload), "taken": upload.when.isoformat(), "liked": upload.liked, "is_public": upload.public, "web_url": storage.url(upload.web_key), "full_url": storage.url(upload.original_key)} for upload in uploads]}


@app.get("/api/liked-photos", dependencies=[Depends(require_photos)])
def liked_photos(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.execute(text("SELECT u.id, u.web_key, u.original_key, u.width, u.height, coalesce(u.taken_at, u.created_at) AS taken, array_agg(l.person ORDER BY l.created_at) FILTER (WHERE l.person <> 'Earlier likes') AS liked_by, bool_or(l.role = ANY(:roles)) AS preferred FROM photo_likes l JOIN uploads u ON u.id = l.upload_id WHERE u.archived_at IS NULL GROUP BY u.id ORDER BY bool_or(l.role = ANY(:roles)) DESC, count(*) DESC, max(l.created_at) DESC LIMIT :limit"), {"roles": LIKE_PRIORITY_ROLES, "limit": min(max(limit, 1), 500)}).all()
    dogs, names, boxes = photo_dogs(db, [row.id for row in rows])
    return {"priority_roles": LIKE_PRIORITY_ROLES, "photos": [{"upload_id": row.id, "dogs": dogs.get(row.id, []), "dog_names": names.get(row.id, []), "boxes": boxes.get(row.id, []), **web_size(row), "preferred": row.preferred, "liked_by": row.liked_by or [], "taken": row.taken.isoformat(), "web_url": storage.url(row.web_key), "full_url": storage.url(row.original_key)} for row in rows]}


@app.post("/api/decisions", dependencies=[Depends(require_studio)])
def record_decision(upload_id: int = Form(...), decision: str = Form(...), source: str = Form("content_studio"), decided_by: str = Form(""), note: str = Form(""), db: Session = Depends(get_db)):
    upload = db.get(Upload, upload_id)
    if not upload or decision not in ("approve", "reject"):
        raise HTTPException(status_code=400)
    db.add(PhotoDecision(upload_id=upload.id, decision=decision, source=source.strip()[:40], decided_by=decided_by.strip()[:120], note=note.strip()[:2000], appeal=upload.appeal))
    db.commit()
    return {"ok": True}


@app.get("/albums", dependencies=[Depends(require_viewer)])
def albums_page(request: Request, show: str = "", db: Session = Depends(get_db)):
    person = request.session.get("person", "")
    query = select(Album).options(selectinload(Album.items).selectinload(AlbumItem.upload), selectinload(Album.items).selectinload(AlbumItem.photo)).order_by(Album.created_at.desc())
    mine = db.scalars(query.where(Album.created_by == person)).all()
    show = "all" if request.session.get("guest") else show if show in ("mine", "all") else ("mine" if mine else "all")
    albums = mine if show == "mine" else db.scalars(query).all()
    return templates.TemplateResponse(request, "albums.html", {"albums": albums, "show": show, "mine_count": len(mine)})


@app.post("/albums", dependencies=[Depends(require_staff)])
def create_album(request: Request, name: str = Form(...), description: str = Form(""), db: Session = Depends(get_db)):
    album = Album(name=name.strip()[:160] or "New album", description=description.strip(), share_token=secrets.token_urlsafe(16), created_by=request.session.get("person", ""))
    db.add(album)
    db.commit()
    return RedirectResponse(f"/albums/{album.id}/add", status_code=303)


@app.get("/albums/{album_id}", dependencies=[Depends(require_viewer)])
def album_page(request: Request, album_id: int, view: str = "", db: Session = Depends(get_db)):
    album = get_album(request, album_id, db)
    manage = can_manage(request, album)
    grid = manage and view not in ("cards", "photos")
    return templates.TemplateResponse(request, "album.html", {"album": album, "share": album_share(request, album), "manage": manage, "grid": grid, **({} if grid else album_reveal(album, view, db)), "next_christmas": date(datetime.now(LOCAL_TZ).year, 12, 25)})


@app.post("/albums/{album_id}", dependencies=[Depends(require_staff)])
def update_album(request: Request, album_id: int, name: str = Form(...), description: str = Form(""), countdown: str = Form(""), reveal_until: str = Form(""), db: Session = Depends(get_db)):
    album = get_album(request, album_id, db, manage=True)
    album.name = name.strip()[:160] or album.name
    album.description = description.strip()
    album.reveal_until = parse_date(reveal_until) if countdown == "on" else None
    db.commit()
    return RedirectResponse(f"/albums/{album_id}", status_code=303)


@app.post("/albums/{album_id}/delete", dependencies=[Depends(require_staff)])
def delete_album(request: Request, album_id: int, db: Session = Depends(get_db)):
    db.delete(get_album(request, album_id, db, manage=True))
    db.commit()
    return RedirectResponse("/albums", status_code=303)


@app.get("/albums/{album_id}/add", dependencies=[Depends(require_staff)])
def album_add_page(request: Request, album_id: int, source: str = "", db: Session = Depends(get_db)):
    album = get_album(request, album_id, db, manage=True)
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.present.desc(), Dog.name)).all()
    if source.isdigit():
        dog = next((dog for dog in dogs if dog.id == int(source)), None)
        choices = [("photo", photo) for photo in dog.photos] if dog else []
    elif source == "other":
        choices = [("upload", upload) for upload in db.scalars(select(Upload).where(Upload.status == "kept").order_by(func.coalesce(Upload.taken_at, Upload.created_at).desc()))]
    else:
        choices = []
    added = {("upload", item.upload_id) for item in album.items if item.upload_id} | {("photo", item.photo_id) for item in album.items if item.photo_id}
    added |= {("photo", image.id) for kind, image in choices if kind == "photo" and image.upload_id and ("upload", image.upload_id) in added}
    return templates.TemplateResponse(request, "album_add.html", {"album": album, "dogs": dogs, "source": source, "choices": choices, "added": added})


@app.post("/albums/{album_id}/add", dependencies=[Depends(require_staff)])
def album_add(request: Request, album_id: int, photos: list[int] = Form([]), uploads: list[int] = Form([]), db: Session = Depends(get_db)):
    album = get_album(request, album_id, db, manage=True)
    person = request.session.get("person", "")
    for photo in db.scalars(select(Photo).where(Photo.id.in_(photos))):
        add_to_album(album, photo.upload_id, None if photo.upload_id else photo.id, person)
    for upload_id in db.scalars(select(Upload.id).where(Upload.id.in_(uploads))):
        add_to_album(album, upload_id, None, person)
    db.commit()
    return RedirectResponse(f"/albums/{album_id}", status_code=303)


@app.post("/albums/{album_id}/photos", dependencies=[Depends(require_staff)])
def album_upload(request: Request, album_id: int, files: list[UploadFile], db: Session = Depends(get_db)):
    album = get_album(request, album_id, db, manage=True)
    for upload_file in files:
        upload, _ = store_upload(upload_file, "kept", db, f"{datetime.now(LOCAL_TZ):%Y-%m-%d} album {album.name}"[:60], request.session.get("person", ""))
        add_to_album(album, upload.id, None, request.session.get("person", ""))
        db.commit()
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"count": len(album.items)})
    return RedirectResponse(f"/albums/{album_id}", status_code=303)


@app.post("/albums/{album_id}/items/{item_id}/remove", dependencies=[Depends(require_staff)])
def album_remove(request: Request, album_id: int, item_id: int, db: Session = Depends(get_db)):
    album = get_album(request, album_id, db, manage=True)
    item = db.get(AlbumItem, item_id)
    if item and item.album_id == album.id:
        db.delete(item)
        db.commit()
    return RedirectResponse(f"/albums/{album_id}", status_code=303)


@app.get("/a/{token}")
def public_album(request: Request, token: str, view: str = "", db: Session = Depends(get_db)):
    album = db.scalar(select(Album).where(Album.share_token == token))
    if not album:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(request, "album_public.html", {"album": album, "public": True, **album_reveal(album, view, db)})


def album_zip(album: Album, items: list[AlbumItem]):
    buffer = io.BytesIO()
    stem = re.sub(r"[^A-Za-z0-9]+", "-", album.name).strip("-") or "album"
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for index, item in enumerate(items, start=1):
            archive.writestr(f"{stem}-{index:02}.jpg", storage.get(item.image.web_key))
    return Response(buffer.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{stem}.zip"'})


@app.get("/albums/{album_id}/items/{item_id}/file", dependencies=[Depends(require_staff)])
def album_item_file(request: Request, album_id: int, item_id: int, db: Session = Depends(get_db)):
    album = get_album(request, album_id, db)
    item = db.get(AlbumItem, item_id)
    if not item or item.album_id != album.id or not item.image:
        raise HTTPException(status_code=404)
    return Response(storage.get(item.image.web_key), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/albums/{album_id}/download", dependencies=[Depends(require_staff)])
def album_download(request: Request, album_id: int, db: Session = Depends(get_db)):
    album = get_album(request, album_id, db)
    return album_zip(album, [item for item in album.items if item.image])


@app.get("/a/{token}/download")
def public_album_download(token: str, db: Session = Depends(get_db)):
    album = db.scalar(select(Album).where(Album.share_token == token))
    if not album:
        raise HTTPException(status_code=404)
    return album_zip(album, [item for item in album_reveal(album, "photos", db)["shown"] if item.image])


def album_reveal(album: Album, view: str, db: Session):
    if not album.reveal_until or not album.items:
        return {"days": None, "shown": album.items, "view": "photos"}
    today = datetime.now(LOCAL_TZ).date()
    images = [item.image for item in album.items]
    upload_ids = [item.upload_id for item in album.items if item.upload_id]
    names = {}
    for upload_id, name in db.execute(select(Photo.upload_id, Dog.name).join(Dog, Dog.id == Photo.dog_id).where(Photo.upload_id.in_(upload_ids or [-1])).order_by(Dog.name)):
        names.setdefault(upload_id, []).append(name)
    first = album.reveal_until - timedelta(days=len(album.items))
    days = []
    for index, item in enumerate(album.items):
        when = first + timedelta(days=index)
        name = " and ".join(names.get(item.upload_id, [])) if item.upload_id else (item.photo.dog.name if item.photo and item.photo.dog else "")
        days.append({"date": when, "item": item, "image": item.image, "name": name, "open": when <= today, "today": when == today, "left": (album.reveal_until - when).days})
    big = {"date": album.reveal_until, "open": album.reveal_until <= today, "images": images if album.reveal_until <= today else [], "christmas": album.reveal_until.month == 12 and album.reveal_until.day == 25}
    shown = [day["item"] for day in days if day["open"]]
    return {"days": days, "big": big, "shown": album.items if big["open"] else shown, "view": "photos" if view == "photos" else "countdown", "left": (album.reveal_until - today).days, "today": today, "tz": LOCAL_TZ}


def dog_scores(face: Face, db: Session, only: list[int] | None = None):
    query = select(Face.dog_id, Face.vector).where(Face.dog_id.is_not(None), Face.review.is_(False), Face.excluded == "", Face.id != face.id)
    rows = db.execute(query.where(Face.dog_id.in_(only)) if only else query.where(Face.dog_id.not_in(face.not_dogs or [-1]))).all()
    if not rows:
        return {}
    labels = np.array([row.dog_id for row in rows])
    sims = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows]) @ np.frombuffer(face.vector, dtype=np.float32)
    return {int(dog_id): float(sims[labels == dog_id].max()) for dog_id in np.unique(labels)}


def dogs_here(upload: Upload | None, db: Session, cache: dict | None = None):
    if not STAY_FILTER or upload is None or upload.old_import:
        return set()
    day = (upload.photo_date or upload.when).astimezone(LOCAL_TZ).date()
    cache = {} if cache is None else cache
    if day not in cache:
        cache[day] = set(db.scalars(text("""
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
        """), {"day": day, "margin": STAY_MARGIN_DAYS, "zone": LOCAL_TZ.key}))
    return cache[day]


def likely_dogs(face: Face, db: Session, cache: dict | None = None):
    here = dogs_here(face.upload, db, cache)
    return sorted(((dog_id, score) for dog_id, score in dog_scores(face, db).items() if not here or dog_id in here), key=lambda item: -item[1])


def barely_known(face: Face, skip: set[int], db: Session, cache: dict | None = None):
    here = dogs_here(face.upload, db, cache) - skip - set(face.not_dogs or [])
    known = dict(db.execute(select(Face.dog_id, func.count(Face.id)).where(Face.dog_id.in_(here or [-1]), Face.confirmed.is_(True), Face.review.is_(False), Face.excluded == "").group_by(Face.dog_id)).tuples().all())
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.id.in_([dog_id for dog_id in here if known.get(dog_id, 0) < REFERENCE_MIN] or [-1])).order_by(func.lower(Dog.name))).all()
    return [{"dog": dog, "known": known.get(dog.id, 0)} for dog in dogs]


def dog_choices(db: Session):
    return db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.present.desc(), func.lower(Dog.name))).all()


MIXED_CACHE = {"key": None, "at": 0.0, "pairs": []}


def mixed_pairs(db: Session):
    key = tuple(db.execute(select(func.count(Face.id), func.max(Face.id), func.max(Face.checked_at)).where(Face.dog_id.is_not(None))).one())
    if MIXED_CACHE["key"] == key and datetime.now(UTC).timestamp() - MIXED_CACHE["at"] < 600:
        return MIXED_CACHE["pairs"]
    rows = db.execute(select(Face.dog_id, Face.vector, Face.confirmed, Face.review, Face.predicted_dog_id, Face.upload_id).where(Face.dog_id.is_not(None), Face.excluded == "")).all()
    pairs = []
    labels = np.array([row.dog_id for row in rows])
    ids, counts = np.unique(labels, return_counts=True) if rows else (np.array([]), np.array([]))
    if len(rows) >= 20 and len(ids) >= 2:
        vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
        sims = vectors @ vectors.T
        np.fill_diagonal(sims, -1.0)
        uploads = np.array([row.upload_id or -1 for row in rows])
        sims[(uploads[:, None] == uploads[None, :]) & (uploads[:, None] != -1)] = -1.0
        per_dog = np.stack([sims[:, labels == dog_id].max(axis=1) for dog_id in ids], axis=1)
        own_index = np.searchsorted(ids, labels)
        own = per_dog[np.arange(len(rows)), own_index]
        per_dog[np.arange(len(rows)), own_index] = -2.0
        rival = ids[per_dog.argmax(axis=1)]
        near = (per_dog.max(axis=1) >= own - 0.02) & (counts[own_index] >= 2)
        alike, fixed = {}, {}
        present = {(row.upload_id, row.dog_id) for row in rows if row.upload_id}
        for index, row in enumerate(rows):
            pair = tuple(sorted((int(row.dog_id), int(rival[index]))))
            if near[index] and not row.confirmed and (row.upload_id, int(rival[index])) not in present:
                alike[pair] = alike.get(pair, 0) + 1
            if row.review:
                fixed[pair] = fixed.get(pair, 0) + 1
            elif row.confirmed and row.predicted_dog_id and row.predicted_dog_id != row.dog_id:
                other = tuple(sorted((int(row.dog_id), int(row.predicted_dog_id))))
                fixed[other] = fixed.get(other, 0) + 1
        ranked = sorted(alike, key=lambda pair: -(alike[pair] + 2 * fixed.get(pair, 0)))
        dogs = {dog.id: dog for dog in db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.id.in_({dog_id for pair in ranked[:3] for dog_id in pair})))}
        pairs = [{"dogs": [dogs[pair[0]], dogs[pair[1]]], "alike": alike[pair], "fixed": fixed.get(pair, 0)} for pair in ranked[:3] if alike[pair] >= 2 and pair[0] in dogs and pair[1] in dogs]
    MIXED_CACHE.update(key=key, at=datetime.now(UTC).timestamp(), pairs=pairs)
    return pairs


def card_dog(dog: Dog):
    return {"id": dog.id, "name": dog.name, "thumb": storage.small_url(dog.cover.thumb_key) if dog.cover else ""}


@app.get("/sort", dependencies=[Depends(require_staff)])
def sort_page(request: Request, pair: str = "", db: Session = Depends(get_db)):
    query = select(Face).options(selectinload(Face.upload)).join(Upload, Upload.id == Face.upload_id).where(Face.dog_id.is_(None), Face.group_key.is_(None), Upload.archived_at.is_(None), func.cardinality(Face.candidates) == 2)
    chosen = [int(value) for value in pair.split("-") if value.isdigit()][:2]
    if len(chosen) == 2:
        query = query.where(Face.candidates.any(chosen[0]), Face.candidates.any(chosen[1]))
    faces = db.scalars(query.order_by(Face.id).limit(80)).all()
    dogs = {dog.id: dog for dog in db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.id.in_({dog_id for face in faces for dog_id in face.candidates})))}
    cards = [(face, card_dog(dogs[face.candidates[0]]), card_dog(dogs[face.candidates[1]])) for face in faces if all(dog_id in dogs for dog_id in face.candidates)]
    return templates.TemplateResponse(request, "sort.html", {"cards": cards, "everyone": dog_choices(db)})


def photo_rounds(db: Session):
    choices = json.loads(setting("round_joins", db, "{}"))
    rows = db.execute(text("""
        select id, camera, moment, sum(starts) over (order by camera, id) as number
        from (
            select u.id, u.camera_taken_at as camera, coalesce(u.photo_date, u.taken_at, u.created_at) as moment,
                case when u.camera_taken_at - lag(u.camera_taken_at) over (order by u.camera_taken_at, u.id) <= make_interval(secs => :gap) or u.id = any(:joined) then 0 else 1 end as starts
            from uploads u
            where u.camera_taken_at is not null and date_trunc('second', u.camera_taken_at) = u.camera_taken_at and not u.old_import and u.date_source <> 'upload'
        ) shots
        order by camera, id
    """), {"gap": ROUND_GAP_SECONDS, "joined": [int(upload_id) for upload_id, joined in choices.items() if joined]}).all()
    pieces, dogs = {}, {}
    for row in rows:
        pieces.setdefault(row.number, []).append(row)
    for upload_id, dog_id, confirmed in db.execute(select(Face.upload_id, Face.dog_id, Face.confirmed).where(Face.upload_id.is_not(None), Face.dog_id.is_not(None), Face.excluded == "")):
        dogs.setdefault(upload_id, []).append((dog_id, ROUND_NAMED_MIN if confirmed else 1))
    rounds = []
    for shots in pieces.values():
        piece = SimpleNamespace(shots=shots, starts=[], dogs=Counter(), by_hand=any(choices.get(str(shot.id)) for shot in shots))
        for shot in shots:
            for dog_id, weight in dogs.get(shot.id, ()):
                piece.dogs[dog_id] += weight
        place = next((place for place in range(len(rounds) - 1, -1, -1) if sure_dogs(rounds[place]) or len(rounds[place].shots) >= ROUND_LOOSE_PHOTOS), None)
        if place is not None and shots[0].camera - rounds[place].shots[-1].camera <= ROUND_JOIN_GAP and sure_dogs(piece) and sure_dogs(piece) == sure_dogs(rounds[place]) and all(choices.get(str(part.shots[0].id), True) for part in [*rounds[place + 1:], piece]):
            for part in [*rounds[place + 1:], piece]:
                rounds[place].shots += part.shots
                rounds[place].starts += [part.shots[0].id, *part.starts]
                rounds[place].dogs += part.dogs
                rounds[place].by_hand |= part.by_hand
            del rounds[place + 1:]
        else:
            rounds.append(piece)
    return rounds


def sure_dogs(found: SimpleNamespace):
    return {dog_id for dog_id, weight in found.dogs.items() if weight >= ROUND_NAMED_MIN}


def maybe_same_round(parts: list[SimpleNamespace]):
    named = [sure_dogs(part) for part in parts if sure_dogs(part)]
    return parts[-1].shots[0].camera - parts[0].shots[-1].camera <= ROUND_JOIN_GAP and all(one & other for one, other in zip(named, named[1:]))


def save_round_joins(upload_ids: list[int], joined: bool | None, db: Session):
    row = db.get(AppSetting, "round_joins") or AppSetting(name="round_joins", value="{}")
    row.value = json.dumps({**json.loads(row.value), **{str(upload_id): joined for upload_id in upload_ids}})
    db.add(row)


def round_faces(upload_ids: list[int], db: Session):
    alone = select(Face.upload_id).where(Face.excluded == "", Face.upload_id.in_(upload_ids)).group_by(Face.upload_id).having(func.count(Face.id) < MANY_DOGS)
    return db.scalars(select(Face).options(selectinload(Face.upload)).join(Upload, Upload.id == Face.upload_id).where(Face.upload_id.in_(alone), Face.excluded == "", Face.review.is_(False), Upload.archived_at.is_(None), Upload.status == "done").order_by(Upload.camera_taken_at, Upload.id)).all()


def get_round(upload_id: int, db: Session):
    found = next((found for found in photo_rounds(db) if any(shot.id == upload_id for shot in found.shots)), None)
    if not found:
        raise HTTPException(status_code=404)
    return found, round_faces([shot.id for shot in found.shots], db)


def round_scores(faces: list[Face], db: Session):
    rows = db.execute(select(Face.dog_id, Face.vector, Face.reference).where(Face.dog_id.is_not(None), Face.confirmed.is_(True), Face.review.is_(False), Face.excluded == "", Face.upload_id.is_(None) | Face.upload_id.not_in([face.upload_id for face in faces]))).all()
    if not rows or not faces:
        return {}
    labels = np.array([row.dog_id for row in rows])
    anchors = np.array([row.reference for row in rows])
    sims = np.stack([np.frombuffer(face.vector, dtype=np.float32) for face in faces]) @ np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows]).T
    scores = {}
    for dog_id in np.unique(labels).tolist():
        mine = labels == dog_id
        best = sims[:, mine].max(axis=1)
        scores[dog_id] = REFERENCE_WEIGHT * sims[:, mine & anchors].max(axis=1) + (1 - REFERENCE_WEIGHT) * best if (mine & anchors).any() else best
    return scores


@app.get("/rounds", dependencies=[Depends(require_staff)])
def rounds_page(request: Request, db: Session = Depends(get_db)):
    alone = select(Face.upload_id).where(Face.excluded == "").group_by(Face.upload_id).having(func.count(Face.id) < MANY_DOGS)
    waiting = set(db.scalars(select(Face.upload_id).join(Upload, Upload.id == Face.upload_id).where(Face.dog_id.is_(None), Face.excluded == "", Face.upload_id.in_(alone), Upload.archived_at.is_(None), Upload.status == "done")))
    rounds = photo_rounds(db)
    found = [(place, found.shots, [shot.id for shot in found.shots if shot.id in waiting]) for place, found in reversed(list(enumerate(rounds)))]
    found = [(place, shots, ids) for place, shots, ids in found if len(ids) >= ROUND_MIN_PHOTOS][:ROUNDS_SHOWN]
    uploads = {upload.id: upload for upload in db.scalars(select(Upload).where(Upload.id.in_([upload_id for _, _, ids in found for upload_id in ids[::(len(ids) + 4) // 5]] or [-1])))}
    names = {}
    for upload_id, name in db.execute(select(Photo.upload_id, Dog.name).join(Dog, Dog.id == Photo.dog_id).where(Photo.upload_id.in_([shot.id for _, shots, _ in found for shot in shots] or [-1]), Photo.archived_at.is_(None))):
        names.setdefault(upload_id, []).append(name)
    choices = json.loads(setting("round_joins", db, "{}"))
    days = {}
    later = None
    for place, shots, ids in found:
        start = shots[0].moment.astimezone(LOCAL_TZ)
        if later and later["start"].date() == start.date() and choices.get(str(later["id"]), "") is not None and maybe_same_round(rounds[place:later["place"] + 1]):
            later["earlier"] = shots[0].id
        later = {"id": shots[0].id, "place": place, "earlier": None, "joined": "hand" if rounds[place].by_hand else "app" if rounds[place].starts else "", "start": start, "end": shots[-1].moment.astimezone(LOCAL_TZ), "photos": len(shots), "waiting": len(ids), "samples": [uploads[upload_id] for upload_id in ids if upload_id in uploads], "named": sorted({name for shot in shots for name in names.get(shot.id, [])})}
        days.setdefault(start.date(), []).append(later)
    return templates.TemplateResponse(request, "rounds.html", {"days": days, "pending": db.scalar(select(func.count(Upload.id)).where(Upload.status == "pending"))})


@app.get("/rounds/{upload_id}", dependencies=[Depends(require_staff)])
def round_page(request: Request, upload_id: int, db: Session = Depends(get_db)):
    found, faces = get_round(upload_id, db)
    shots = found.shots
    scores = round_scores([face for face in faces if not face.confirmed], db)
    here = dogs_here(faces[0].upload, db) if faces else set()
    dogs = sorted(dog_choices(db), key=lambda dog: (dog.id not in here, -float(scores[dog.id].mean()) if dog.id in scores else 1.0))
    return templates.TemplateResponse(request, "round.html", {"shots": shots, "start": shots[0].moment.astimezone(LOCAL_TZ), "end": shots[-1].moment.astimezone(LOCAL_TZ), "faces": faces, "dogs": dogs, "here": here, "names": {dog.id: dog.name for dog in dogs}, "limit": ROUND_DOGS})


@app.post("/rounds/{upload_id}/join", dependencies=[Depends(require_staff)])
def join_rounds(upload_id: int, earlier: int = Form(...), db: Session = Depends(get_db)):
    rounds = photo_rounds(db)
    places = [next((place for place, found in enumerate(rounds) if any(shot.id == wanted for shot in found.shots)), None) for wanted in (earlier, upload_id)]
    if None in places or places[0] >= places[1]:
        raise HTTPException(status_code=404)
    save_round_joins([start for found in rounds[places[0]:places[1] + 1] for start in (found.starts if found is rounds[places[0]] else [found.shots[0].id, *found.starts])], True, db)
    db.commit()
    return RedirectResponse(f"/rounds#round-{rounds[places[0]].shots[0].id}", status_code=303)


@app.post("/rounds/{upload_id}/apart", dependencies=[Depends(require_staff)])
def keep_round_apart(upload_id: int, db: Session = Depends(get_db)):
    first = get_round(upload_id, db)[0].shots[0].id
    save_round_joins([first], None, db)
    db.commit()
    return RedirectResponse(f"/rounds#round-{first}", status_code=303)


@app.post("/rounds/{upload_id}/split", dependencies=[Depends(require_staff)])
def split_round(upload_id: int, db: Session = Depends(get_db)):
    found = get_round(upload_id, db)[0]
    choices = json.loads(setting("round_joins", db, "{}"))
    save_round_joins(found.starts + [shot.id for shot in found.shots if choices.get(str(shot.id))], False, db)
    db.commit()
    return RedirectResponse(f"/rounds#round-{found.shots[0].id}", status_code=303)


@app.on_event("startup")
def join_told_rounds():
    with SessionLocal() as db:
        if db.get(AppSetting, "round_joins"):
            return
        rounds = photo_rounds(db)
        for first, last in ((4989, 5097), (5540, 5590), (5591, 5696)):
            inside = [found for found in rounds if any(first <= shot.id <= last for shot in found.shots)]
            save_round_joins([start for found in inside for start in (found.starts if found is inside[0] else [found.shots[0].id, *found.starts])], True, db)
            print(f"rounds joined as Arturo said uploads={first}-{last} pieces_before={[len(found.shots) for found in inside]}", flush=True)
        if any(found.shots[0].id == 5098 for found in rounds):
            save_round_joins([5098], None, db)
        db.commit()
        print(f"rounds before={len(rounds)} after={len(photo_rounds(db))} joined_by_app={[(found.shots[0].id, len(found.starts) + 1) for found in photo_rounds(db) if found.starts]}", flush=True)


@app.post("/rounds/{upload_id}/sort", dependencies=[Depends(require_staff)])
def sort_round(upload_id: int, dogs: list[int] = Form([]), samples: list[str] = Form([]), db: Session = Depends(get_db)):
    names = dict(db.execute(select(Dog.id, Dog.name)).tuples().all())
    faces = get_round(upload_id, db)[1]
    chosen = [dog_id for dog_id in dict.fromkeys(dogs) if dog_id in names]
    if not chosen or not faces:
        raise HTTPException(status_code=400)
    given = {int(face_id): int(dog_id) for face_id, _, dog_id in (sample.partition(":") for sample in samples) if face_id.isdigit() and dog_id.isdigit() and int(dog_id) in chosen}
    known = {face.id: face.dog_id for face in faces if face.confirmed} | given
    match = db.scalar(select(RecognizerSetting.value).where(RecognizerSetting.name == "match")) or 0.72
    scores = round_scores(faces, db)
    vectors = np.stack([np.frombuffer(face.vector, dtype=np.float32) for face in faces])
    for index, face in enumerate(faces):
        if known.get(face.id) in chosen:
            scores[known[face.id]] = np.maximum(scores.get(known[face.id], -1.0), vectors @ vectors[index])
    answers = []
    for index, face in enumerate(faces):
        if face.confirmed:
            continue
        ranked = sorted(((float(scores[dog_id][index]) if dog_id in scores else -1.0, dog_id) for dog_id in chosen), reverse=True)
        away = max(((float(values[index]), dog_id) for dog_id, values in scores.items() if dog_id not in chosen and dog_id in names), default=(-1.0, 0))
        if face.id in given:
            answers.append({"face": face.id, "dog": given[face.id], "why": ""})
        elif away[0] >= match and away[0] - ranked[0][0] >= TIE_GAP:
            answers.append({"face": face.id, "dog": None, "why": f"Looks more like {names[away[1]]}"})
        elif len(ranked) > 1 and (ranked[-1][0] <= -1.0 or ranked[0][0] - ranked[1][0] < ROUND_MARGIN):
            answers.append({"face": face.id, "dog": None, "why": f"{names[ranked[0][1]]} or {names[ranked[1][1]]}"})
        else:
            answers.append({"face": face.id, "dog": ranked[0][1], "why": ""})
    return JSONResponse({"answers": answers})


@app.post("/rounds/{upload_id}", dependencies=[Depends(require_staff)])
def save_round(request: Request, upload_id: int, answers: list[str] = Form([]), db: Session = Depends(get_db)):
    found, faces = get_round(upload_id, db)
    shots = found.shots
    names = dict(db.execute(select(Dog.id, Dog.name)).tuples().all())
    chosen = {int(face_id): int(dog_id) for face_id, _, dog_id in (answer.partition(":") for answer in answers) if face_id.isdigit() and dog_id.isdigit() and int(dog_id) in names}
    faces = [face for face in faces if face.id in chosen and not face.confirmed]
    title = f"Round of {shots[0].moment.astimezone(LOCAL_TZ):%b %-d, %-I:%M %p}: {', '.join(sorted({names[chosen[face.id]] for face in faces}))}"[:200]
    tokens = []
    for face in faces:
        tokens.append(remember_step(face.upload_id, db))
        move_face(face, chosen[face.id], db)
        face.candidates, face.group_key, face.confirmed, face.checked_at = [], None, True, datetime.now(UTC)
    log_change(request, db, "round", tokens, title)
    save_round_joins(found.starts, True, db)
    db.commit()
    MIXED_CACHE.update(key=None)
    start_recognizer()
    token = None
    if tokens:
        token = secrets.token_urlsafe(9)
        UNDO_STEPS[token] = {"steps": tokens}
    return JSONResponse({"done": len(faces), "undo": token})


REFERENCE_MAX = int(os.getenv("REFERENCE_MAX", "10"))
UNDO_FIELDS = ("dog_id", "predicted_dog_id", "group_key", "confirmed", "review", "checked_at", "candidates", "not_dogs", "excluded", "reference", "pinned", "skip_reference")
SNAPSHOT_TABLES = {"faces": "id, upload_id, photo_id, dog_id, group_key, score, predicted_dog_id, confirmed, checked_at, not_dogs, candidates, review, excluded, reference, pinned, skip_reference", "dog_photos": "*", "uploads": "id, status, archived_at, archive_reason, keep_id, liked, public", "dogs": "id, cover_photo_id, cover_key, cover_crop", "person_photos": "*", "album_items": "*"}
HISTORY_KINDS = {"swipe": "Swipe answers", "quick_sort": "Quick sort answers", "reference": "Reference photo changes"}
UNDO_STEPS: dict[str, dict] = {}
UNDO_KEPT = 2000


def remember_step(upload_id: int | None, db: Session):
    if not upload_id:
        return None
    token = secrets.token_urlsafe(9)
    UNDO_STEPS[token] = {
        "upload": upload_id,
        "status": db.get(Upload, upload_id).status,
        "archived_at": db.get(Upload, upload_id).archived_at,
        "archive_reason": db.get(Upload, upload_id).archive_reason,
        "liked": db.get(Upload, upload_id).liked,
        "public": db.get(Upload, upload_id).public,
        "background": db.get(Upload, upload_id).background,
        "background_by": db.get(Upload, upload_id).background_by,
        "faces": {face.id: {name: (list(value) if isinstance(value, list) else value) for name in UNDO_FIELDS for value in [getattr(face, name)]} for face in db.scalars(select(Face).where(Face.upload_id == upload_id))},
        "dogs": set(db.scalars(select(Photo.dog_id).where(Photo.upload_id == upload_id))),
        "token": token,
    }
    for old in list(UNDO_STEPS)[:-UNDO_KEPT]:
        UNDO_STEPS.pop(old)
    return token


def claude_entry(image: Photo | Upload, db: Session):
    photos = [image] if isinstance(image, Photo) else db.scalars(select(Photo).where(Photo.upload_id == image.id, Photo.archived_at.is_(None)).order_by(Photo.id)).all()
    return {"ref": f"p{photos[0].id}" if len(photos) == 1 else f"o{image.id}", "dogs": ", ".join(dict.fromkeys(photo.dog.name for photo in photos))}


@app.get("/claude/photos", dependencies=[Depends(require_claude_share)])
def claude_photos(refs: list[str] = Query([]), db: Session = Depends(get_db)):
    found = []
    for ref in dict.fromkeys(refs):
        kind, _, number = ref.partition(":")
        image = db.get(Photo if kind == "photo" else Upload, int(number)) if kind in ("photo", "upload") and number.isdigit() else None
        if image:
            found.append(claude_entry(image, db))
    return JSONResponse(found)


@app.get("/claude/photos/{ref}.jpg", dependencies=[Depends(require_claude_share)])
def claude_photo(ref: str, db: Session = Depends(get_db)):
    image = db.get(Photo if ref[0] == "p" else Upload, int(ref[1:])) if re.fullmatch(r"[po]\d{1,9}", ref) else None
    if not image:
        raise HTTPException(status_code=404)
    picture = Image.open(io.BytesIO(storage.get(image.thumb_key))).convert("RGB")
    labelled = Image.new("RGB", (picture.width, picture.height + CLAUDE_LABEL_HEIGHT), "#1D2B36")
    labelled.paste(picture, (0, 0))
    ImageDraw.Draw(labelled).text((16, picture.height + CLAUDE_LABEL_HEIGHT // 2), ref, fill="#FFFFFF", font=ImageFont.load_default(size=28), anchor="lm")
    buffer = io.BytesIO()
    labelled.save(buffer, "JPEG", quality=85)
    return Response(buffer.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/photos/bulk", dependencies=[Depends(require_staff)])
def bulk_photos(request: Request, refs: list[str] = Form([]), action: str = Form(...), target: str = Form(""), album_id: str = Form(""), new_name: str = Form(""), db: Session = Depends(get_db)):
    dog = db.get(Dog, int(target)) if target.isdigit() else None
    if action in ("move", "tag") and not dog or action not in ("move", "tag", "like", "unlike", "public", "private", "delete", "album", "background", "not_background"):
        raise HTTPException(status_code=400)
    album = None
    if action == "album":
        album = get_album(request, int(album_id), db, manage=True) if album_id.isdigit() else Album(name=new_name.strip()[:160], share_token=secrets.token_urlsafe(16), created_by=request.session.get("person", "")) if new_name.strip() else None
        if not album:
            raise HTTPException(status_code=400)
        db.add(album)
    tokens, done, skipped, now = [], 0, 0, datetime.now(UTC)
    for ref in dict.fromkeys(refs):
        kind, _, number = ref.partition(":")
        image = db.get(Photo if kind == "photo" else Upload, int(number)) if kind in ("photo", "upload") and number.isdigit() else None
        upload = db.get(Upload, image.upload_id) if kind == "photo" and image and image.upload_id else image if kind == "upload" else None
        if not image or not upload:
            skipped += 1
            continue
        if action == "delete" and (upload.liked or upload.public):
            skipped += 1
            continue
        if action != "album":
            tokens.append(remember_step(upload.id, db))
        if action == "move" and kind == "photo" and image.dog_id != dog.id:
            faces = db.scalars(select(Face).options(selectinload(Face.upload)).where(Face.upload_id == upload.id, Face.dog_id == image.dog_id)).all()
            for face in faces:
                move_face(face, dog.id, db)
                face.confirmed, face.review, face.checked_at, face.excluded = True, False, now, ""
            if not faces:
                link_photo(upload, dog.id, db)
                db.flush()
                kept = db.scalar(select(Photo.id).where(Photo.upload_id == upload.id, Photo.dog_id == dog.id))
                db.execute(update(AlbumItem).where(AlbumItem.photo_id == image.id).values(photo_id=kept))
                db.execute(update(Dog).where(Dog.cover_photo_id == image.id).values(cover_photo_id=None))
                db.delete(image)
        elif action in ("move", "tag"):
            link_photo(upload, dog.id, db)
        elif action in ("like", "unlike"):
            set_like(request, db, upload.id, None, action == "like")
        elif action in ("public", "private"):
            upload.public = action == "public"
            db.execute(update(Photo).where(Photo.upload_id == upload.id).values(public=upload.public))
        elif action in ("background", "not_background"):
            set_background(request, upload, action == "background")
        elif action == "delete":
            archive_upload(upload, "bad", db)
        elif action == "album":
            add_to_album(album, upload.id, None, request.session.get("person", ""))
        db.flush()
        done += 1
    log_change(request, db, "bulk", tokens, f"{ {'move': 'Moved', 'tag': 'Tagged', 'like': 'Liked', 'unlike': 'Unliked', 'public': 'Made public', 'private': 'Made private', 'delete': 'Deleted', 'background': 'Added to Backgrounds the', 'not_background': 'Took out of Backgrounds the'}.get(action, 'Changed') } selected photos" + (f" to {dog.name}" if dog else ""))
    db.commit()
    MIXED_CACHE.update(key=None)
    if action in ("move", "tag"):
        start_recognizer()
    token = None
    if tokens:
        token = secrets.token_urlsafe(9)
        UNDO_STEPS[token] = {"steps": tokens}
    return JSONResponse({"ok": True, "done": done, "skipped": skipped, "undo": token, "album": {"id": album.id, "name": album.name} if album else None})


@app.get("/faces/{face_id}/top", dependencies=[Depends(require_staff)])
def face_top(face_id: int, skip: list[int] = Query([]), db: Session = Depends(get_db)):
    face = db.get(Face, face_id)
    if not face:
        return JSONResponse({"dogs": []})
    ranked = [item for item in likely_dogs(face, db) if item[0] not in skip][:5]
    dogs = {dog.id: dog for dog in db.scalars(select(Dog).options(selectinload(Dog.photos)).where(Dog.id.in_([dog_id for dog_id, _ in ranked] or [-1])))}
    return JSONResponse({"dogs": [card_dog(dogs[dog_id]) for dog_id, _ in ranked if dog_id in dogs]})


def restore_step(step: dict, db: Session):
    upload = db.get(Upload, step["upload"])
    if not upload:
        return
    saved = {int(face_id): fields for face_id, fields in step["faces"].items()}
    for face in db.scalars(select(Face).where(Face.id.in_(list(saved) or [-1]))):
        for name, value in saved[face.id].items():
            setattr(face, name, datetime.fromisoformat(value) if name == "checked_at" and isinstance(value, str) else value)
    for photo in db.scalars(select(Photo).where(Photo.upload_id == upload.id)).all():
        if photo.dog_id not in step["dogs"]:
            db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=None, upload_id=upload.id))
            db.execute(update(Dog).where(Dog.cover_photo_id == photo.id).values(cover_photo_id=None))
            db.delete(photo)
    db.flush()
    for dog_id in step["dogs"]:
        if db.get(Dog, dog_id):
            link_photo(upload, dog_id, db)
    archived_at = datetime.fromisoformat(step["archived_at"]) if isinstance(step["archived_at"], str) else step["archived_at"]
    upload.status, upload.archived_at, upload.archive_reason, upload.liked, upload.public = step["status"], archived_at, step["archive_reason"], step["liked"], step["public"]
    if "background" in step:
        upload.background, upload.background_by = step["background"], step["background_by"]
    db.execute(update(Photo).where(Photo.upload_id == upload.id).values(archived_at=archived_at, liked=step["liked"], public=step["public"]))


def log_change(request: Request, db: Session, kind: str, tokens: list, title: str = ""):
    steps = [UNDO_STEPS[token] for token in tokens if token in UNDO_STEPS]
    if not steps:
        return
    db.flush()
    items = [{"upload": step["upload"], "before": sorted(step["dogs"]), "after": sorted(set(db.scalars(select(Photo.dog_id).where(Photo.upload_id == step["upload"])))), "deleted": bool(db.get(Upload, step["upload"]).archived_at and not step["archived_at"]), "token": step["token"]} for step in steps]
    saved = json.loads(json.dumps([{**step, "dogs": sorted(step["dogs"])} for step in steps], default=str))
    actor = request.session.get("person", "") or ("Admin" if request.session.get("admin") else "")
    last = db.scalars(select(ChangeSet).order_by(ChangeSet.id.desc()).limit(1)).first()
    entry = last if last and last.kind == kind and last.actor == actor and last.source == "person" and not last.reverted_at and last.updated_at > datetime.now(UTC) - timedelta(minutes=30) and kind in HISTORY_KINDS else ChangeSet(actor=actor, kind=kind, source="person", title=title or HISTORY_KINDS.get(kind, kind), steps="[]", items="[]", count=0)
    entry.steps = json.dumps(json.loads(entry.steps) + saved)
    entry.items = json.dumps(json.loads(entry.items) + items)
    entry.count = len(json.loads(entry.items))
    entry.updated_at = datetime.now(UTC)
    db.add(entry)


def take_snapshot(schema: str, db: Session):
    db.commit()
    db.execute(text("set transaction isolation level repeatable read"))
    db.execute(text(f"create schema {schema}"))
    counts = {}
    for table, columns in SNAPSHOT_TABLES.items():
        db.execute(text(f"create table {schema}.{table} as select {columns} from {table}"))
        counts[table] = db.scalar(text(f"select count(*) from {schema}.{table}"))
        if counts[table] != db.scalar(text(f"select count(*) from {table}")):
            raise RuntimeError(f"snapshot of {table} does not match")
    return counts


def restore_snapshot(schema: str, db: Session):
    columns = {table: ", ".join(db.scalars(text("select a.column_name from information_schema.columns a join information_schema.columns b on b.column_name = a.column_name and b.table_schema = 'public' and b.table_name = a.table_name where a.table_schema = :schema and a.table_name = :table order by a.ordinal_position"), {"schema": schema, "table": table})) for table in ("dog_photos", "person_photos")}
    db.execute(text(f"update faces f set dog_id = (select d.id from dogs d where d.id = s.dog_id), group_key = s.group_key, score = s.score, predicted_dog_id = (select d.id from dogs d where d.id = s.predicted_dog_id), confirmed = s.confirmed, checked_at = s.checked_at, not_dogs = s.not_dogs, candidates = s.candidates, review = s.review, excluded = s.excluded, reference = s.reference, pinned = s.pinned, skip_reference = s.skip_reference from {schema}.faces s where s.id = f.id"))
    db.execute(text(f"update uploads u set status = s.status, archived_at = s.archived_at, archive_reason = s.archive_reason, keep_id = s.keep_id, liked = s.liked, public = s.public from {schema}.uploads s where s.id = u.id"))
    db.execute(text(f"update album_items a set photo_id = null, upload_id = p.upload_id from dog_photos p where a.photo_id = p.id and not exists (select 1 from {schema}.dog_photos s where s.id = p.id) and exists (select 1 from {schema}.uploads s where s.id = p.upload_id)"))
    db.execute(text(f"update dogs d set cover_photo_id = null from dog_photos p where d.cover_photo_id = p.id and not exists (select 1 from {schema}.dog_photos s where s.id = p.id) and exists (select 1 from {schema}.uploads s where s.id = p.upload_id)"))
    db.execute(text(f"delete from dog_photos p where not exists (select 1 from {schema}.dog_photos s where s.id = p.id) and exists (select 1 from {schema}.uploads s where s.id = p.upload_id)"))
    db.execute(text(f"insert into dog_photos ({columns['dog_photos']}) select {columns['dog_photos']} from {schema}.dog_photos s where not exists (select 1 from dog_photos p where p.id = s.id) and exists (select 1 from dogs d where d.id = s.dog_id) and (s.upload_id is null or exists (select 1 from uploads u where u.id = s.upload_id)) on conflict do nothing"))
    db.execute(text(f"update dog_photos p set liked = s.liked, public = s.public, archived_at = s.archived_at from {schema}.dog_photos s where s.id = p.id"))
    db.execute(text(f"delete from person_photos p where not exists (select 1 from {schema}.person_photos s where s.id = p.id) and exists (select 1 from {schema}.uploads s where s.id = p.upload_id)"))
    db.execute(text(f"insert into person_photos ({columns['person_photos']}) select {columns['person_photos']} from {schema}.person_photos s where not exists (select 1 from person_photos p where p.id = s.id) and exists (select 1 from people x where x.id = s.person_id) and exists (select 1 from uploads u where u.id = s.upload_id) on conflict do nothing"))
    db.execute(text(f"update album_items a set photo_id = (select p.id from dog_photos p where p.id = s.photo_id), upload_id = s.upload_id from {schema}.album_items s where s.id = a.id and (s.upload_id is not null or exists (select 1 from dog_photos p where p.id = s.photo_id))"))
    db.execute(text(f"update dogs d set cover_photo_id = (select p.id from dog_photos p where p.id = s.cover_photo_id), cover_key = s.cover_key, cover_crop = s.cover_crop from {schema}.dogs s where s.id = d.id"))


@app.post("/undo", dependencies=[Depends(require_staff)])
def undo_step(token: str = Form(...), db: Session = Depends(get_db)):
    step = UNDO_STEPS.pop(token, None)
    if not step:
        return JSONResponse({"ok": False}, status_code=404)
    for inner in step.get("steps", []):
        undo_step(inner, db)
    if "steps" in step:
        return JSONResponse({"ok": True})
    if not db.get(Upload, step["upload"]):
        return JSONResponse({"ok": False}, status_code=404)
    restore_step(step, db)
    for entry in db.scalars(select(ChangeSet).where(ChangeSet.source == "person", ChangeSet.items.contains(token)).order_by(ChangeSet.id.desc()).limit(3)):
        items = [item for item in json.loads(entry.items) if item.get("token") != token]
        entry.steps = json.dumps([saved for saved in json.loads(entry.steps) if saved.get("token") != token])
        entry.items, entry.count = json.dumps(items), len(items)
        if not items:
            db.delete(entry)
    db.commit()
    MIXED_CACHE.update(key=None)
    return JSONResponse({"ok": True})


@app.get("/history", dependencies=[Depends(require_staff)])
def history_page(request: Request, db: Session = Depends(get_db)):
    entries = db.scalars(select(ChangeSet).order_by(ChangeSet.id.desc()).limit(60)).all()
    shown = [(entry, json.loads(entry.items)) for entry in entries]
    upload_ids = {item["upload"] for _, items in shown for item in items[:60] if "upload" in item}
    uploads = {upload.id: upload for upload in db.scalars(select(Upload).where(Upload.id.in_(upload_ids or {-1})))}
    names = dict(db.execute(select(Dog.id, Dog.name)).all())
    return templates.TemplateResponse(request, "history.html", {"shown": shown, "uploads": uploads, "names": names, "admin": request.session.get("admin")})


@app.post("/history/{entry_id}/revert", dependencies=[Depends(require_admin)])
def revert_change(request: Request, entry_id: int, db: Session = Depends(get_db)):
    entry = db.get(ChangeSet, entry_id)
    if not entry or entry.reverted_at:
        return RedirectResponse("/history", status_code=303)
    actor = request.session.get("person", "") or "Admin"
    if entry.snapshot:
        schema = f"snap_{datetime.now(UTC):%Y%m%d%H%M%S}"
        counts = take_snapshot(schema, db)
        db.add(ChangeSet(actor=actor, source="snapshot", kind="snapshot", title="Snapshot before going back", snapshot=schema, items=json.dumps([counts]), count=0))
        restore_snapshot(entry.snapshot, db)
        db.add(ChangeSet(actor=actor, source="revert", kind="revert", title=f"Went back to: {entry.title}", items="[]", count=0))
    else:
        steps = json.loads(entry.steps)
        tokens = [remember_step(upload_id, db) for upload_id in dict.fromkeys(step["upload"] for step in steps) if db.get(Upload, upload_id)]
        for step in reversed(steps):
            restore_step(step, db)
        log_change(request, db, "revert", tokens, f"Undid: {entry.title}")
    entry.reverted_at, entry.reverted_by = datetime.now(UTC), actor
    db.commit()
    MIXED_CACHE.update(key=None)
    start_recognizer()
    return RedirectResponse("/history", status_code=303)


@app.on_event("startup")
def add_sascha_and_winnie():
    with SessionLocal() as db:
        if db.get(AppSetting, "sascha_winnie"):
            return
        stay = "Stay: Tue Dec 22, 7:00 AM to Wed Dec 23, 4:00 PM\nRun #5"
        cards = [("Sascha", "Medium", f"Female, intact\nLab/Terrier cross\nBlack with white on the chest\n30 lbs\n20 months old\n{stay}\nLooks a lot like Winnie: Sascha is the smaller one, with white on the chest"), ("Winnie", "Large", f"Full name: Winifred\nFemale, spayed\nLab cross\nAll black\n60 lbs\n4 years old\n{stay}\nLooks a lot like Sascha: Winnie is the bigger one, all black")]
        pair = []
        for name, size, notes in cards:
            dog = db.scalar(select(Dog).where(func.lower(Dog.name).in_([name.lower(), "sasha" if name == "Sascha" else "winifred"])))
            if not dog:
                dog = Dog(name=name, size=size, notes=notes, arrival=date(2026, 12, 22), departure=date(2026, 12, 23), present=True, share_token=secrets.token_urlsafe(16))
                dog.visits.append(Visit(action="check_in", person="Arturo"))
                db.add(dog)
                db.flush()
            pair.append(dog.id)
        db.add(LookAlike(dog_a=min(pair), dog_b=max(pair), added_by="Arturo"))
        db.add(AppSetting(name="sascha_winnie", value="done"))
        db.commit()
        print(f"added Sascha and Winnie dogs={pair} as look-alikes", flush=True)


@app.post("/dogs/{dog_id}/look-alikes", dependencies=[Depends(require_staff)])
def add_look_alike(request: Request, dog_id: int, other: int = Form(...), db: Session = Depends(get_db)):
    get_dog(dog_id, db)
    if other != dog_id and db.get(Dog, other) and not db.scalar(select(LookAlike.id).where(LookAlike.dog_a == min(dog_id, other), LookAlike.dog_b == max(dog_id, other))):
        db.add(LookAlike(dog_a=min(dog_id, other), dog_b=max(dog_id, other), added_by=request.session.get("person", "")))
        db.commit()
        start_recognizer()
    return RedirectResponse(f"/dogs/{dog_id}/edit", status_code=303)


@app.post("/dogs/{dog_id}/look-alikes/{pair_id}/remove", dependencies=[Depends(require_staff)])
def remove_look_alike(dog_id: int, pair_id: int, db: Session = Depends(get_db)):
    db.execute(delete(LookAlike).where(LookAlike.id == pair_id, (LookAlike.dog_a == dog_id) | (LookAlike.dog_b == dog_id)))
    db.commit()
    return RedirectResponse(f"/dogs/{dog_id}/edit", status_code=303)


@app.on_event("startup")
def snapshot_before_reference_audit():
    with SessionLocal() as db:
        if db.scalar(select(ChangeSet.id).where(ChangeSet.snapshot == "snap_before_reference_audit")):
            return
        try:
            counts = take_snapshot("snap_before_reference_audit", db)
            db.add(ChangeSet(actor="Backup", source="snapshot", kind="snapshot", title="Snapshot before the reference recheck", snapshot="snap_before_reference_audit", items=json.dumps([counts]), count=0))
            db.commit()
            print(f"snapshot before reference audit saved and checked {counts}", flush=True)
        except Exception as error:
            db.rollback()
            print(f"snapshot before reference audit failed {error}", flush=True)


@app.post("/sort/{face_id}", dependencies=[Depends(require_staff)])
def sort_answer(request: Request, face_id: int, choice: str = Form(...), db: Session = Depends(get_db)):
    face = db.get(Face, face_id)
    if not face or face.dog_id is not None or len(face.candidates) != 2:
        return JSONResponse({"done": True})
    token = remember_step(face.upload_id, db)
    if choice in ("skip", "delete"):
        if choice == "delete" and (face.upload.liked or face.upload.public):
            return JSONResponse({"error": "protected"}, status_code=409)
        if choice == "delete":
            archive_upload(face.upload, "bad", db)
        face.candidates, face.group_key, face.excluded, face.checked_at = [], -3, "skipped", datetime.now(UTC)
        log_change(request, db, "quick_sort", [token])
        db.commit()
        return JSONResponse({"done": True, "undo": token})
    if choice.isdigit() and int(choice) not in face.candidates and db.get(Dog, int(choice)):
        face.dog_id, face.candidates, face.group_key, face.checked_at, face.confirmed, face.review = int(choice), [], None, datetime.now(UTC), True, False
        link_photo(face.upload, face.dog_id, db)
        log_change(request, db, "quick_sort", [token])
        db.commit()
        return JSONResponse({"done": True, "undo": token})
    if choice.isdigit() and int(choice) in face.candidates:
        chosen = int(choice)
        scores = dog_scores(face, db, face.candidates)
        other = next(dog_id for dog_id in face.candidates if dog_id != chosen)
        conflict = chosen in scores and scores.get(other, -1.0) - scores[chosen] > CONFLICT_GAP
        face.dog_id = chosen
        face.candidates = []
        face.checked_at = datetime.now(UTC)
        face.confirmed = not conflict
        face.review = conflict
        link_photo(face.upload, chosen, db)
        log_change(request, db, "quick_sort", [token])
        db.commit()
        start_recognizer()
        return JSONResponse({"done": True, "conflict": conflict, "undo": token})
    face.not_dogs = sorted(set(face.not_dogs) | set(face.candidates))
    ranked = likely_dogs(face, db)
    match = db.scalar(select(RecognizerSetting.value).where(RecognizerSetting.name == "match")) or 0.72
    if len(ranked) >= 2 and ranked[0][1] >= match - SWIPE_BAND:
        face.candidates = [ranked[0][0], ranked[1][0]]
        db.commit()
        pair = [db.get(Dog, dog_id) for dog_id in face.candidates]
        return JSONResponse({"next": {"left": card_dog(pair[0]), "right": card_dog(pair[1])}})
    face.candidates = []
    face.group_key = face.id
    face.checked_at = datetime.now(UTC)
    log_change(request, db, "quick_sort", [token])
    db.commit()
    return JSONResponse({"done": True, "unnamed": True, "undo": token})


@app.post("/sort/{face_id}/review", dependencies=[Depends(require_admin)])
def sort_review(face_id: int, action: str = Form(...), db: Session = Depends(get_db)):
    face = db.get(Face, face_id)
    if face and face.review and face.dog_id:
        if action.isdigit() and db.get(Dog, int(action)):
            move_face(face, int(action), db)
        face.review = False
        face.confirmed = True
        face.checked_at = datetime.now(UTC)
        db.commit()
    return RedirectResponse("/cleanup#review", status_code=303)



@app.on_event("startup")
def recheck_loose_matches():
    with SessionLocal() as db:
        if setting("recheck_loose_dec20", db):
            return
        faces = db.scalars(select(Face).options(selectinload(Face.upload)).where(Face.id.in_(LOOSE_MATCHES), Face.confirmed.is_(False), Face.review.is_(False), Face.dog_id.is_not(None), Face.dog_id == Face.predicted_dog_id, Face.upload_id.is_not(None))).all()
        for face in faces:
            old = face.dog_id
            ranked = sorted(dog_scores(face, db).items(), key=lambda item: -item[1])
            face.dog_id, face.predicted_dog_id, face.group_key = None, None, None
            face.candidates = [dog_id for dog_id, _ in ranked[:2]] if len(ranked) >= 2 else []
            if not face.candidates:
                face.group_key = face.id
            db.flush()
            if not db.scalar(select(Face.id).where(Face.upload_id == face.upload_id, Face.dog_id == old)):
                for photo in db.scalars(select(Photo).where(Photo.upload_id == face.upload_id, Photo.dog_id == old)).all():
                    db.execute(update(Dog).where(Dog.cover_photo_id == photo.id).values(cover_photo_id=None))
                    db.delete(photo)
        db.add(AppSetting(name="recheck_loose_dec20", value=datetime.now(UTC).isoformat()))
        db.commit()
        print(f"sent back to the swipe faces={len(faces)} of {len(LOOSE_MATCHES)}", flush=True)


@app.on_event("startup")
def audit_examples():
    with SessionLocal() as db:
        if setting("audit_dec22", db):
            return
        mamba, maui = (MAMBA_MAUI["mamba"], MAMBA_MAUI["maui"]) if db.get(Dog, MAMBA_MAUI["mamba"]) and db.get(Dog, MAMBA_MAUI["maui"]) else (-1, -1)
        moved = 0
        for photo in db.scalars(select(Photo).where(Photo.id.in_(MAMBA_MAUI["maui_copies"]), Photo.dog_id == mamba)).all():
            faces = db.scalars(select(Face).where((Face.photo_id == photo.id) | ((Face.upload_id == photo.upload_id) & (Face.dog_id == mamba) & Face.upload_id.is_not(None)))).all()
            for face in faces:
                face.dog_id, face.photo_id = maui, None
            db.flush()
            twin = db.scalar(select(Photo.id).where(Photo.dog_id == maui, Photo.original_key == photo.original_key))
            if twin:
                db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=twin))
                db.delete(photo)
            else:
                photo.dog_id = maui
            moved += 1
        db.flush()
        unnamed = 0
        for dog_id, ids in ((mamba, MAMBA_MAUI["mamba_others"]), (maui, MAMBA_MAUI["maui_others"])):
            for photo in db.scalars(select(Photo).where(Photo.id.in_(ids), Photo.dog_id == dog_id)).all():
                upload = db.get(Upload, photo.upload_id) if photo.upload_id else None
                if not upload:
                    upload = Upload(filename=photo.filename, content_type=photo.content_type, original_key=photo.original_key, web_key=photo.web_key, thumb_key=photo.thumb_key, width=photo.width, height=photo.height, size_bytes=photo.size_bytes, sha256="", taken_at=photo.taken_at, camera_taken_at=photo.camera_taken_at, status="done")
                    db.add(upload)
                    db.flush()
                for face in db.scalars(select(Face).where((Face.photo_id == photo.id) | ((Face.upload_id == upload.id) & (Face.dog_id == dog_id)))).all():
                    face.dog_id, face.photo_id, face.upload_id, face.confirmed, face.predicted_dog_id = None, None, upload.id, False, None
                    face.not_dogs = sorted(set(face.not_dogs or []) | {dog_id})
                    face.group_key = face.id
                if db.get(Dog, dog_id).cover_photo_id == photo.id:
                    db.get(Dog, dog_id).cover_photo_id = None
                db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=None, upload_id=upload.id))
                db.flush()
                db.delete(photo)
                unnamed += 1
        db.flush()
        groups = db.execute(update(Face).where(Face.dog_id == maui, (Face.photo_id.in_(MAMBA_MAUI["maui_groups"])) | Face.upload_id.in_(select(Photo.upload_id).where(Photo.id.in_(MAMBA_MAUI["maui_groups"]), Photo.upload_id.is_not(None)))).values(excluded="by_hand")).rowcount
        db.flush()
        rows = db.execute(select(Face.id, Face.dog_id, Face.vector).where(Face.dog_id.is_not(None), Face.review.is_(False), Face.excluded == "")).all()
        twins = stray = 0
        if len(rows) > 20:
            ids = np.array([row.id for row in rows])
            labels = np.array([row.dog_id for row in rows])
            vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
            sims = vectors @ vectors.T
            same = (sims >= 0.995) & (labels[:, None] != labels[None, :])
            twin_ids = set(ids[same.any(axis=1)].tolist())
            dogs, counts = np.unique(labels, return_counts=True)
            centroids = np.stack([vectors[labels == dog_id].mean(axis=0) for dog_id in dogs])
            centroids = centroids / np.linalg.norm(centroids, axis=1, keepdims=True)
            to_centroid = vectors @ centroids.T
            own_index = np.searchsorted(dogs, labels)
            own = to_centroid[np.arange(len(rows)), own_index]
            rival = to_centroid.copy()
            rival[np.arange(len(rows)), own_index] = -2.0
            closer = rival.max(axis=1) - own > 0.03
            stray_ids = set(ids[closer & (counts[own_index] >= 5)].tolist()) - twin_ids
            db.execute(update(Face).where(Face.id.in_(twin_ids or {-1})).values(excluded="twin"))
            db.execute(update(Face).where(Face.id.in_(stray_ids or {-1})).values(excluded="stray"))
            twins, stray = len(twin_ids), len(stray_ids)
        db.add(AppSetting(name="audit_dec22", value=datetime.now(UTC).isoformat()))
        db.commit()
        MIXED_CACHE.update(key=None)
        print(f"audit moved_to_maui={moved} sent_to_unnamed={unnamed} maui_group_faces_left_out={groups} twins_left_out={twins} strays_left_out={stray} examples={len(rows)}", flush=True)
    start_recognizer()



RUDY_TO_TOBY = {"rudy": 19, "toby": 21}


@app.on_event("startup")
def move_rudy_to_toby():
    with SessionLocal() as db:
        if setting("rudy19_to_toby", db):
            return
        rudy, toby = db.get(Dog, RUDY_TO_TOBY["rudy"]), db.get(Dog, RUDY_TO_TOBY["toby"])
        if not rudy or not toby or "rudy" not in rudy.name.lower() or "toby" not in toby.name.lower():
            print("rudy to toby skipped", flush=True)
            return
        rows = db.execute(select(Face.dog_id, Face.vector).where(Face.dog_id.is_not(None), Face.dog_id != rudy.id, Face.review.is_(False), Face.excluded == "")).all()
        labels = np.array([row.dog_id for row in rows])
        vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
        dogs = np.unique(labels)
        centroids = np.stack([vectors[labels == dog_id].mean(axis=0) for dog_id in dogs])
        centroids = centroids / np.linalg.norm(centroids, axis=1, keepdims=True)
        names = dict(db.execute(select(Dog.id, Dog.name)).all())
        record = {"to_toby": [], "to_unnamed": [], "photos_to_toby": [], "photos_to_unnamed": []}
        for photo in db.scalars(select(Photo).where(Photo.dog_id == rudy.id)).all():
            faces = db.scalars(select(Face).where(Face.dog_id == rudy.id, (Face.photo_id == photo.id) | ((Face.upload_id == photo.upload_id) & Face.upload_id.is_not(None)))).all()
            verdicts = []
            for face in faces:
                sims = centroids @ np.frombuffer(face.vector, dtype=np.float32)
                order = np.argsort(-sims)[:3]
                verdicts.append((face, int(dogs[order[0]]), ", ".join(f"{names.get(int(dogs[i]))} {sims[i]:.2f}" for i in order)))
            tobys = [face for face, best, _ in verdicts if best == toby.id]
            print(f"rudy19 photo={photo.id} faces={[(face.id, text) for face, _, text in verdicts]} url={storage.url(photo.web_key)}", flush=True)
            if tobys or not faces:
                for face in tobys:
                    face.dog_id = toby.id
                    face.not_dogs = sorted(set(face.not_dogs or []) | {rudy.id})
                    record["to_toby"].append(face.id)
                upload = db.get(Upload, photo.upload_id) if photo.upload_id else None
                for face in [face for face, best, _ in verdicts if best != toby.id]:
                    if not upload:
                        upload = Upload(filename=photo.filename, content_type=photo.content_type, original_key=photo.original_key, web_key=photo.web_key, thumb_key=photo.thumb_key, width=photo.width, height=photo.height, size_bytes=photo.size_bytes, sha256="", taken_at=photo.taken_at, camera_taken_at=photo.camera_taken_at, status="done")
                        db.add(upload)
                        db.flush()
                    face.dog_id, face.photo_id, face.upload_id, face.confirmed, face.predicted_dog_id = None, None, upload.id, False, None
                    face.not_dogs = sorted(set(face.not_dogs or []) | {rudy.id})
                    face.group_key = face.id
                    record["to_unnamed"].append(face.id)
                twin = db.scalar(select(Photo.id).where(Photo.dog_id == toby.id, (Photo.original_key == photo.original_key) | ((Photo.upload_id == photo.upload_id) & Photo.upload_id.is_not(None))))
                if twin:
                    db.execute(update(Face).where(Face.photo_id == photo.id).values(photo_id=twin))
                    db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=twin))
                    if rudy.cover_photo_id == photo.id:
                        rudy.cover_photo_id = None
                    db.flush()
                    db.delete(photo)
                else:
                    photo.dog_id = toby.id
                record["photos_to_toby"].append(photo.id)
            else:
                upload = db.get(Upload, photo.upload_id) if photo.upload_id else None
                if not upload:
                    upload = Upload(filename=photo.filename, content_type=photo.content_type, original_key=photo.original_key, web_key=photo.web_key, thumb_key=photo.thumb_key, width=photo.width, height=photo.height, size_bytes=photo.size_bytes, sha256="", taken_at=photo.taken_at, camera_taken_at=photo.camera_taken_at, status="done")
                    db.add(upload)
                    db.flush()
                for face in faces:
                    face.dog_id, face.photo_id, face.upload_id, face.confirmed, face.predicted_dog_id = None, None, upload.id, False, None
                    face.not_dogs = sorted(set(face.not_dogs or []) | {rudy.id})
                    face.group_key = face.id
                    record["to_unnamed"].append(face.id)
                if rudy.cover_photo_id == photo.id:
                    rudy.cover_photo_id = None
                db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=None, upload_id=upload.id))
                db.flush()
                db.delete(photo)
                record["photos_to_unnamed"].append(photo.id)
        if rudy.cover_photo_id and not db.get(Photo, rudy.cover_photo_id):
            rudy.cover_photo_id = None
        db.add(AppSetting(name="rudy19_to_toby", value=json.dumps(record)))
        db.commit()
        MIXED_CACHE.update(key=None)
        print(f"rudy19 to toby faces_to_toby={len(record['to_toby'])} faces_to_unnamed={len(record['to_unnamed'])} photos_to_toby={len(record['photos_to_toby'])} photos_to_unnamed={len(record['photos_to_unnamed'])} left_with_rudy19={db.scalar(select(func.count(Photo.id)).where(Photo.dog_id == rudy.id))}", flush=True)
    start_recognizer()


@app.on_event("startup")
def toby_cover_photo():
    with SessionLocal() as db:
        if setting("toby_face14", db) or not setting("rudy19_to_toby", db):
            return
        face, toby = db.get(Face, 14), db.get(Dog, RUDY_TO_TOBY["toby"])
        upload = db.get(Upload, face.upload_id) if face and face.upload_id else None
        if not upload or not toby or face.dog_id:
            print(f"toby face14 skipped dog={face.dog_id if face else None}", flush=True)
            return
        face.dog_id, face.confirmed, face.group_key, face.predicted_dog_id = toby.id, True, None, None
        link_photo(upload, toby.id, db)
        db.add(AppSetting(name="toby_face14", value=datetime.now(UTC).isoformat()))
        db.commit()
        MIXED_CACHE.update(key=None)
        print(f"toby face14 moved upload={upload.id}", flush=True)


def find_stevie(db: Session):
    found = db.scalars(select(Dog).where(Dog.name.ilike("%stev%") | Dog.name.ilike("%stiv%") | Dog.name.ilike("%stef%") | Dog.name.ilike("%stie%"))).all()
    print(f"stevie lookup dogs={[(dog.id, dog.name) for dog in found]} all={sorted(db.scalars(select(Dog.name)).all())}", flush=True)
    return found[0] if len(found) == 1 else None


@app.on_event("startup")
def audit_stevie_maui():
    with SessionLocal() as db:
        if setting("audit_stevie_maui", db):
            return
        stevie = find_stevie(db)
        maui = db.get(Dog, MAMBA_MAUI["maui"])
        if not stevie or not maui:
            print("stevie maui audit skipped", flush=True)
            return
        rows = db.execute(select(Face.id, Face.dog_id, Face.vector, Face.confirmed).where(Face.dog_id.is_not(None), Face.review.is_(False), Face.excluded == "")).all()
        ids = np.array([row.id for row in rows])
        labels = np.array([row.dog_id for row in rows])
        confirmed = np.array([bool(row.confirmed) for row in rows])
        vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
        pair = np.isin(labels, [stevie.id, maui.id])
        centroids = {dog_id: vectors[labels == dog_id].mean(axis=0) for dog_id in (stevie.id, maui.id)}
        centroids = {dog_id: value / np.linalg.norm(value) for dog_id, value in centroids.items()}
        own = np.array([vectors[i] @ centroids[labels[i]] if pair[i] else 0 for i in range(len(rows))])
        other = np.array([vectors[i] @ centroids[maui.id if labels[i] == stevie.id else stevie.id] if pair[i] else 0 for i in range(len(rows))])
        sims = vectors[pair] @ vectors[pair].T
        pair_ids, pair_labels = ids[pair], labels[pair]
        twin_ids = set(pair_ids[((sims >= 0.995) & (pair_labels[:, None] != pair_labels[None, :])).any(axis=1)].tolist())
        stray_ids = set(ids[pair & ~confirmed & (other - own > 0.03)].tolist()) - twin_ids
        db.execute(update(Face).where(Face.id.in_(twin_ids or {-1})).values(excluded="twin"))
        db.execute(update(Face).where(Face.id.in_(stray_ids or {-1})).values(excluded="stray"))
        db.add(AppSetting(name="audit_stevie_maui", value=json.dumps({"twins": sorted(twin_ids), "strays": sorted(stray_ids)})))
        db.commit()
        MIXED_CACHE.update(key=None)
        counts = {name: int(((labels == dog_id) & pair).sum()) for name, dog_id in (("stevie", stevie.id), ("maui", maui.id))}
        confirmed_counts = {name: int(((labels == dog_id) & confirmed).sum()) for name, dog_id in (("stevie", stevie.id), ("maui", maui.id))}
        print(f"stevie maui audit stevie_id={stevie.id} faces={counts} confirmed={confirmed_counts} twins_left_out={len(twin_ids)} strays_left_out={len(stray_ids)} stevie_strays={len([i for i in stray_ids if labels[ids == i][0] == stevie.id])}", flush=True)
    start_recognizer()


@app.on_event("startup")
def audit_biscuit_stevie():
    with SessionLocal() as db:
        for face_id in (14, 805, 806, 807, 808, 815, 816, 1062, 1063, 1776, 1777, 1778, 1779, 1768, 1769):
            face = db.get(Face, face_id)
            photo = db.scalar(select(Photo.id).where(Photo.upload_id == face.upload_id, Photo.dog_id == face.dog_id)) if face and face.dog_id else None
            print(f"rudy19 now face={face_id} dog={db.get(Dog, face.dog_id).name if face and face.dog_id else None} photo={photo} upload={face.upload_id if face else None}", flush=True)
        if setting("audit_biscuit_stevie", db):
            return
        stevie = find_stevie(db)
        biscuit = db.scalar(select(Dog).where(Dog.name.ilike("biscuit%")))
        if not stevie or not biscuit:
            print("biscuit stevie audit skipped", flush=True)
            return
        rows = db.execute(select(Face.id, Face.dog_id, Face.vector, Face.confirmed).where(Face.dog_id.in_([stevie.id, biscuit.id]), Face.review.is_(False), Face.excluded == "")).all()
        ids = np.array([row.id for row in rows])
        labels = np.array([row.dog_id for row in rows])
        confirmed = np.array([bool(row.confirmed) for row in rows])
        vectors = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
        centroids = {dog_id: vectors[labels == dog_id].mean(axis=0) for dog_id in (stevie.id, biscuit.id)}
        centroids = {dog_id: value / np.linalg.norm(value) for dog_id, value in centroids.items()}
        own = np.array([vectors[i] @ centroids[labels[i]] for i in range(len(rows))])
        other = np.array([vectors[i] @ centroids[biscuit.id if labels[i] == stevie.id else stevie.id] for i in range(len(rows))])
        sims = vectors @ vectors.T
        twin_ids = set(ids[((sims >= 0.995) & (labels[:, None] != labels[None, :])).any(axis=1)].tolist())
        stray_ids = set(ids[~confirmed & (other - own > 0.03)].tolist()) - twin_ids
        db.execute(update(Face).where(Face.id.in_(twin_ids or {-1})).values(excluded="twin"))
        db.execute(update(Face).where(Face.id.in_(stray_ids or {-1})).values(excluded="stray"))
        db.add(AppSetting(name="audit_biscuit_stevie", value=json.dumps({"twins": sorted(twin_ids), "strays": sorted(stray_ids)})))
        db.commit()
        MIXED_CACHE.update(key=None)
        print(f"biscuit stevie audit biscuit_id={biscuit.id} faces={{'stevie': {int((labels == stevie.id).sum())}, 'biscuit': {int((labels == biscuit.id).sum())}}} twins_left_out={len(twin_ids)} strays_left_out={len(stray_ids)} biscuit_strays={len([i for i in stray_ids if labels[ids == i][0] == biscuit.id])}", flush=True)
    start_recognizer()


@app.on_event("startup")
def toby_vs_elsa():
    with SessionLocal() as db:
        toby, elsa, face = db.get(Dog, RUDY_TO_TOBY["toby"]), db.scalar(select(Dog).where(Dog.name == "Ilsa")), db.get(Face, 805)
        if not toby or not elsa or not face:
            return
        if not setting("toby_face805", db) and face.dog_id == elsa.id and face.upload_id:
            face.dog_id, face.confirmed, face.predicted_dog_id = toby.id, True, None
            face.not_dogs = sorted(set(face.not_dogs or []) | {elsa.id})
            link_photo(db.get(Upload, face.upload_id), toby.id, db)
            db.flush()
            kept = db.scalar(select(Photo.id).where(Photo.upload_id == face.upload_id, Photo.dog_id == toby.id))
            for photo in db.scalars(select(Photo).where(Photo.upload_id == face.upload_id, Photo.dog_id == elsa.id)).all():
                if not db.scalar(select(Face.id).where(Face.upload_id == face.upload_id, Face.dog_id == elsa.id)):
                    db.execute(update(AlbumItem).where(AlbumItem.photo_id == photo.id).values(photo_id=kept))
                    db.execute(update(Dog).where(Dog.cover_photo_id == photo.id).values(cover_photo_id=None))
                    db.delete(photo)
            db.add(AppSetting(name="toby_face805", value=datetime.now(UTC).isoformat()))
            db.commit()
            MIXED_CACHE.update(key=None)
            print(f"toby face805 moved photo={kept}", flush=True)
        anchor = np.frombuffer(face.vector, dtype=np.float32)
        rows = db.execute(select(Face.id, Face.dog_id, Face.vector, Face.confirmed, Face.excluded, Face.upload_id, Face.photo_id).where(Face.dog_id.in_([toby.id, elsa.id]))).all()
        vectors = {row.id: np.frombuffer(row.vector, dtype=np.float32) for row in rows}
        def centre(chosen):
            value = np.mean([vectors[row.id] for row in chosen], axis=0)
            return value / np.linalg.norm(value)
        toby_centre = centre([row for row in rows if row.dog_id == toby.id and row.id != 805]) if any(row.dog_id == toby.id and row.id != 805 for row in rows) else anchor
        elsa_confirmed = [row for row in rows if row.dog_id == elsa.id and row.confirmed]
        elsa_centre = centre(elsa_confirmed) if elsa_confirmed else centre([row for row in rows if row.dog_id == elsa.id])
        print(f"toby elsa counts toby_faces={sum(row.dog_id == toby.id for row in rows)} elsa_faces={sum(row.dog_id == elsa.id for row in rows)} elsa_confirmed={len(elsa_confirmed)} toby_confirmed={sum(row.dog_id == toby.id and row.confirmed for row in rows)}", flush=True)
        for row in rows:
            if row.dog_id != elsa.id:
                continue
            upload = db.get(Upload, row.upload_id) if row.upload_id else None
            photo = db.scalar(select(Photo.id).where(Photo.upload_id == row.upload_id, Photo.dog_id == elsa.id)) if row.upload_id else row.photo_id
            taken = (upload.camera_taken_at or upload.taken_at) if upload else None
            print(f"elsa face={row.id} photo={photo} confirmed={row.confirmed} excluded={row.excluded or '-'} to_p3435={vectors[row.id] @ anchor:.2f} to_toby={vectors[row.id] @ toby_centre:.2f} to_elsa_confirmed={vectors[row.id] @ elsa_centre:.2f} taken={taken}", flush=True)


@app.on_event("startup")
def classify_swipe_pairs():
    with SessionLocal() as db:
        if setting("swipe_pairs_dec22", db):
            return
        swiping = (Face.dog_id.is_(None), Face.group_key.is_(None), Upload.archived_at.is_(None), func.cardinality(Face.candidates) == 2)
        first, second = func.least(Face.candidates[1], Face.candidates[2]), func.greatest(Face.candidates[1], Face.candidates[2])
        pairs = db.execute(select(first, second, func.count(Face.id)).join(Upload, Upload.id == Face.upload_id).where(*swiping).group_by(first, second).having(func.count(Face.id) >= SWIPE_PAIR_MIN)).all()
        rows = db.execute(select(Face.dog_id, Face.vector).where(Face.dog_id.is_not(None), Face.review.is_(False), Face.excluded == "")).all()
        labels = np.array([row.dog_id for row in rows])
        matrix = np.stack([np.frombuffer(row.vector, dtype=np.float32) for row in rows])
        names = dict(db.execute(select(Dog.id, Dog.name)).all())
        record, summary = [], []
        def score(face, dog_id):
            return float((matrix[labels == dog_id] @ np.frombuffer(face.vector, dtype=np.float32)).max()) if (labels == dog_id).any() else 0.0
        for a, b, count in pairs:
            if a not in names or b not in names:
                continue
            swipes = db.scalars(select(Face).join(Upload, Upload.id == Face.upload_id).where(*swiping, first == a, second == b)).all()
            by_photo = {}
            for face in swipes:
                by_photo.setdefault(face.upload_id, []).append(face)
            both = single = left = 0
            for upload_id, waiting in by_photo.items():
                named = {dog_id for dog_id in db.scalars(select(Face.dog_id).where(Face.upload_id == upload_id, Face.dog_id.is_not(None)))}
                choice = {}
                if len(waiting) == 2:
                    one, two = waiting
                    straight = score(one, a) + score(two, b)
                    crossed = score(one, b) + score(two, a)
                    choice = {one.id: a, two.id: b} if straight >= crossed else {one.id: b, two.id: a}
                elif len(waiting) == 1 and len(named & {a, b}) == 1:
                    choice = {waiting[0].id: ({a, b} - named).pop()}
                elif len(waiting) == 1:
                    gap = score(waiting[0], a) - score(waiting[0], b)
                    if abs(gap) >= 0.03:
                        choice = {waiting[0].id: a if gap > 0 else b}
                if not choice:
                    left += len(waiting)
                    continue
                upload = db.get(Upload, upload_id)
                for face in waiting:
                    if face.id in choice:
                        record.append([face.id, list(face.candidates)])
                        face.dog_id = face.predicted_dog_id = choice[face.id]
                        face.candidates = []
                        link_photo(upload, choice[face.id], db)
                if len(choice) == 2 or len(waiting) == 1 and named & {a, b}:
                    both += 1
                else:
                    single += 1
            summary.append(f"{names[a]}/{names[b]} faces={count} photos_both={both} photos_one={single} still_swipe={left}")
        db.add(AppSetting(name="swipe_pairs_dec22", value=json.dumps(record)))
        db.commit()
        MIXED_CACHE.update(key=None)
        print(f"swipe pairs sorted faces={len(record)} " + " | ".join(summary), flush=True)
    start_recognizer()


@app.on_event("startup")
def toby_samples():
    with SessionLocal() as db:
        anchor = db.get(Face, 805)
        if not anchor:
            return
        vector = np.frombuffer(anchor.vector, dtype=np.float32)
        rows = db.execute(select(Face.id, Face.upload_id, Face.confirmed, Face.vector).where(Face.dog_id == RUDY_TO_TOBY["toby"])).all()
        scored = sorted(((float(np.frombuffer(row.vector, dtype=np.float32) @ vector), row) for row in rows), key=lambda item: item[0])
        for value, row in scored[:4] + scored[-4:]:
            photo = db.scalar(select(Photo.id).where(Photo.upload_id == row.upload_id, Photo.dog_id == RUDY_TO_TOBY["toby"])) if row.upload_id else None
            print(f"toby sample face={row.id} photo={photo} confirmed={row.confirmed} to_p3435={value:.2f}", flush=True)
        print(f"toby to_p3435 above_0.6={sum(value >= 0.6 for value, _ in scored)} of {len(scored)}", flush=True)



@app.on_event("startup")
def both_dogs_in_mixed_pairs():
    with SessionLocal() as db:
        if setting("mixed_both_dec22", db):
            return
        MIXED_CACHE.update(key=None)
        record, summary = [], []
        for entry in mixed_pairs(db):
            a, b = entry["dogs"][0].id, entry["dogs"][1].id
            refs = {dog_id: np.stack([np.frombuffer(row, dtype=np.float32) for row in db.scalars(select(Face.vector).where(Face.dog_id == dog_id, Face.confirmed.is_(True), Face.excluded == ""))] or [np.zeros(1, dtype=np.float32)]) for dog_id in (a, b)}
            faces = db.scalars(select(Face).where(Face.dog_id.in_([a, b]), Face.upload_id.is_not(None))).all()
            by_upload = {}
            for face in faces:
                by_upload.setdefault(face.upload_id, []).append(face)
            both = split = 0
            for upload_id, group in by_upload.items():
                labels = {face.dog_id for face in group}
                if labels == {a, b}:
                    both += 1
                    continue
                pending = [face for face in group if not face.confirmed and not face.review]
                if len(group) == 2 and len(pending) == 2 and refs[a].shape[1] > 1 and refs[b].shape[1] > 1:
                    one, two = pending
                    def score(face, dog_id):
                        return float((refs[dog_id] @ np.frombuffer(face.vector, dtype=np.float32)).max())
                    choice = {one.id: a, two.id: b} if score(one, a) + score(two, b) >= score(one, b) + score(two, a) else {one.id: b, two.id: a}
                    for face in pending:
                        if face.dog_id != choice[face.id]:
                            record.append([face.id, face.dog_id])
                            move_face(face, choice[face.id], db)
                            face.predicted_dog_id = choice[face.id]
                    split += 1
            summary.append(f"{entry['dogs'][0].name}/{entry['dogs'][1].name} alike={entry['alike']} photos_with_both_no_longer_asked={both} two_dog_photos_split={split}")
        db.add(AppSetting(name="mixed_both_dec22", value=json.dumps(record)))
        db.commit()
        MIXED_CACHE.update(key=None)
        after = [f"{entry['dogs'][0].name}/{entry['dogs'][1].name} alike={entry['alike']}" for entry in mixed_pairs(db)]
        print(f"mixed pairs both faces_moved={len(record)} " + " | ".join(summary) + " after: " + " | ".join(after), flush=True)



@app.on_event("startup")
def mixed_pairs_after():
    with SessionLocal() as db:
        MIXED_CACHE.update(key=None)
        print("mixed pairs now: " + " | ".join(f"{entry['dogs'][0].name}/{entry['dogs'][1].name} alike={entry['alike']}" for entry in mixed_pairs(db)), flush=True)


DISPLAY_REFRESH_SECONDS = max(10, int(os.getenv("DISPLAY_REFRESH_SECONDS", "30")))
DISPLAY_RELOAD_HOURS = max(1, int(os.getenv("DISPLAY_RELOAD_HOURS", "6")))


def dog_thumb_map(ids):
    ids = sorted({value for value in ids if value})
    if not ids:
        return {}
    with engine.connect() as conn:
        found = board_core.rows(conn, """SELECT d.id, CASE WHEN d.cover_key <> '' AND d.cover_photo_id IS NOT NULL THEN d.cover_key END AS cover_key,
            (SELECT p.thumb_key FROM dog_photos p WHERE p.id = d.cover_photo_id) AS cover_thumb,
            (SELECT p.thumb_key FROM dog_photos p WHERE p.dog_id = d.id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL ORDER BY coalesce(p.taken_at, p.created_at), p.id LIMIT 1) AS first_thumb
            FROM dogs d WHERE d.id = ANY(:ids)""", ids=ids)
    return {row["id"]: row["cover_key"] or row["cover_thumb"] or row["first_thumb"] for row in found}


templates.env.globals["dog_thumb_map"] = dog_thumb_map


def display_context():
    now = datetime.now(LOCAL_TZ)
    day, meal = board_core.current_round(LOCAL_TZ)
    with engine.connect() as conn:
        board = board_core.build_board(conn, day, meal)
        task_columns = board_core.tasks(conn, LOCAL_TZ)
        days = board_core.movements(conn, now.date(), 2)
        working = board_core.on_shift(conn, now)
        recent = board_core.changes(conn, hours=12)[:4]
        here = board_core.rows(conn, "SELECT count(*) AS n FROM dogs WHERE present")[0]["n"]
    moves = []
    for offset, group in enumerate(days):
        for event in group["events"]:
            past = offset == 0 and (event["done"] or (event["time"] and datetime.strptime(event["time"], "%I:%M %p").time() < now.time()))
            moves.append(event | {"label": "Today" if offset == 0 else "Tomorrow", "past": bool(past)})
    upcoming = [event for event in moves if not event["past"]]
    zones = [{"name": lane["name"], "cards": [card for card in lane["cards"] if card["eats_now"]]} for lane in board["zones"]]
    zones = [lane for lane in zones if lane["cards"]]
    done_today = [task for task in task_columns["done"]]
    return {
        "now": now, "day": day, "meal": meal, "meals": board_core.MEALS, "board": board, "zones": zones,
        "doing": task_columns["doing"], "todo": task_columns["todo"][:3], "todo_count": len(task_columns["todo"]), "done_count": len(done_today),
        "moves": upcoming[:5], "moves_left": max(0, len(upcoming) - 5), "today_in": sum(1 for event in moves if event["label"] == "Today" and event["kind"] == "arrives"),
        "today_out": sum(1 for event in moves if event["label"] == "Today" and event["kind"] == "leaves"),
        "working": working, "recent": recent, "here": here,
        "thumbs": dog_thumb_map([event["dog_id"] for event in upcoming[:5]] + [task["dog_id"] for task in task_columns["doing"] + task_columns["todo"][:3]]),
        "round_key": f"{day.isoformat()}-{meal}", "refresh": DISPLAY_REFRESH_SECONDS, "reload_hours": DISPLAY_RELOAD_HOURS,
        "time_zone": str(LOCAL_TZ), "next_round": board_core.clock(board_core.EVENING_START if meal == "am" else board_core.MORNING_START),
    }


@app.get("/display", dependencies=[Depends(require_admin)])
def display_page(request: Request, part: str = ""):
    context = display_context()
    if part == "live":
        return templates.TemplateResponse(request, "_display_live.html", context, headers={"Cache-Control": "no-store"})
    return templates.TemplateResponse(request, "display.html", context)
