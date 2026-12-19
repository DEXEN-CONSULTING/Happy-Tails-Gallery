import hashlib
import io
import os
import re
import secrets
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

from app import storage
from app.db import Base, Dog, Photo, Section, SessionLocal, engine

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")
VARIANT_SIZES = {"web": 2048, "thumb": 720}
SIZES = ["Small", "Medium", "Large"]
LOCAL_TZ = ZoneInfo(os.getenv("TIME_ZONE", "America/Toronto"))
ASSET_VERSION = hashlib.sha1(b"".join(path.read_bytes() for path in sorted(STATIC_DIR.iterdir()))).hexdigest()[:10]

Base.metadata.create_all(engine)
with engine.begin() as connection:
    if "taken_at" not in {column["name"] for column in inspect(connection).get_columns("dog_photos")}:
        connection.execute(text("ALTER TABLE dog_photos ADD COLUMN taken_at TIMESTAMP WITH TIME ZONE"))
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
templates.env.globals["asset_version"] = ASSET_VERSION


def photo_age(moment: datetime):
    local = moment.astimezone(LOCAL_TZ)
    days = (datetime.now(LOCAL_TZ).date() - local.date()).days
    relative = "Today" if days <= 0 else "Yesterday" if days == 1 else f"{days} days ago" if days < 30 else local.strftime("%b %-d, %Y")
    return relative if days >= 30 else f"{relative} · {local.strftime('%b %-d')}"


templates.env.filters["age"] = photo_age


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
        raise HTTPException(status_code=303, headers={"Location": "/login"})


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


def taken_at(image: Image.Image):
    value = image.getexif().get_ifd(0x8769).get(0x9003) or image.getexif().get(0x0132)
    try:
        return datetime.strptime(str(value).strip(), "%Y:%m:%d %H:%M:%S").replace(tzinfo=LOCAL_TZ) if value else None
    except ValueError:
        return None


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
        taken_at=taken,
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
def login_form(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": False})


@app.post("/login")
def login(request: Request, password: str = Form(...)):
    if ADMIN_PASSWORD and secrets.compare_digest(password, ADMIN_PASSWORD):
        request.session["admin"] = True
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"error": True}, status_code=401)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/", dependencies=[Depends(require_admin)])
def index(request: Request, db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.name)).all()
    names = section_names(db)
    sections = [(name, [dog for dog in dogs if dog.section == name]) for name in names]
    sections.append(("No section yet", [dog for dog in dogs if dog.section not in names]))
    sections = [(name, group) for name, group in sections if group]
    return templates.TemplateResponse(request, "index.html", {"sections": sections, "total": len(dogs)})


@app.get("/api/dogs", dependencies=[Depends(require_admin)])
def api_dogs(db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.name)).all()
    return {
        "sections": section_names(db),
        "dogs": [{"id": dog.id, "name": dog.name, "section": dog.section, "photos": len(dog.photos), "thumbs": [storage.url(photo.thumb_key) for photo in dog.photos[:6]]} for dog in dogs],
    }


@app.get("/upload", dependencies=[Depends(require_admin)])
def upload_picker(request: Request, db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.name)).all()
    return templates.TemplateResponse(request, "upload.html", {"dogs": dogs})


@app.get("/sections", dependencies=[Depends(require_admin)])
def sections_page(request: Request, error: str = "", db: Session = Depends(get_db)):
    sections = db.scalars(select(Section).order_by(Section.position, Section.id)).all()
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.name)).all()
    names = [section.name for section in sections]
    groups = {name: [dog for dog in dogs if dog.section == name] for name in names}
    unsorted = [dog for dog in dogs if dog.section not in names]
    return templates.TemplateResponse(request, "sections.html", {"sections": sections, "groups": groups, "unsorted": unsorted, "names": names, "error": error})


@app.post("/dogs/move", dependencies=[Depends(require_admin)])
def move_dogs(dog_ids: list[int] = Form([]), section: str = Form(""), db: Session = Depends(get_db)):
    if dog_ids:
        db.execute(update(Dog).where(Dog.id.in_(dog_ids)).values(section=section if section in section_names(db) else ""))
        db.commit()
    return RedirectResponse("/sections", status_code=303)


@app.post("/sections", dependencies=[Depends(require_admin)])
def create_section(name: str = Form(...), db: Session = Depends(get_db)):
    name = name.strip()[:80]
    if not name or name in section_names(db):
        return RedirectResponse("/sections?error=exists" if name else "/sections", status_code=303)
    db.add(Section(name=name, position=(db.scalar(select(func.max(Section.position))) or 0) + 1))
    db.commit()
    return RedirectResponse("/sections", status_code=303)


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
def delete_section(section_id: int, db: Session = Depends(get_db)):
    section = get_section(section_id, db)
    db.execute(update(Dog).where(Dog.section == section.name).values(section=""))
    db.delete(section)
    db.commit()
    return RedirectResponse("/sections", status_code=303)


@app.get("/dogs/new", dependencies=[Depends(require_admin)])
def new_dog(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "new_dog.html", {"sections": section_names(db), "sizes": SIZES})


@app.post("/dogs", dependencies=[Depends(require_admin)])
def create_dog(name: str = Form(...), section: str = Form(""), size: str = Form(""), photo: UploadFile | None = None, db: Session = Depends(get_db)):
    dog = Dog(name=name.strip()[:120], section=section if section in section_names(db) else "", size=size if size in SIZES else "", share_token=secrets.token_urlsafe(16), arrival=date.today())
    db.add(dog)
    db.commit()
    if photo and photo.filename:
        add_photo(dog, photo.file.read(), photo.filename, photo.content_type or "image/jpeg", db)
    return RedirectResponse(f"/dogs/{dog.id}", status_code=303)


@app.get("/dogs/{dog_id}", dependencies=[Depends(require_admin)])
def dog_detail(request: Request, dog_id: int, db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    return templates.TemplateResponse(request, "dog.html", {"dog": dog, "share": share_links(request, dog)})


@app.get("/dogs/{dog_id}/edit", dependencies=[Depends(require_admin)])
def edit_dog(request: Request, dog_id: int, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "edit_dog.html", {"dog": get_dog(dog_id, db), "sections": section_names(db), "sizes": SIZES})


@app.post("/dogs/{dog_id}", dependencies=[Depends(require_admin)])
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
    storage.delete([key for photo in dog.photos for key in (photo.original_key, photo.web_key, photo.thumb_key)])
    db.delete(dog)
    db.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/dogs/{dog_id}/photos", dependencies=[Depends(require_admin)])
def upload_photos(request: Request, dog_id: int, files: list[UploadFile], db: Session = Depends(get_db)):
    dog = get_dog(dog_id, db)
    for upload in files:
        add_photo(dog, upload.file.read(), upload.filename or "photo.jpg", upload.content_type or "image/jpeg", db)
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"count": len(dog.photos)})
    return RedirectResponse(f"/dogs/{dog_id}", status_code=303)


@app.post("/photos/{photo_id}/cover", dependencies=[Depends(require_admin)])
def set_cover(photo_id: int, db: Session = Depends(get_db)):
    photo = get_photo(photo_id, db)
    photo.dog.cover_photo_id = photo.id
    db.commit()
    return RedirectResponse(f"/dogs/{photo.dog_id}", status_code=303)


@app.post("/photos/{photo_id}/delete", dependencies=[Depends(require_admin)])
def delete_photo(photo_id: int, db: Session = Depends(get_db)):
    photo = get_photo(photo_id, db)
    dog_id = photo.dog_id
    storage.delete([photo.original_key, photo.web_key, photo.thumb_key])
    db.delete(photo)
    db.commit()
    return RedirectResponse(f"/dogs/{dog_id}", status_code=303)


@app.get("/p/{token}")
def owner_gallery(request: Request, token: str, db: Session = Depends(get_db)):
    dog = db.scalar(select(Dog).where(Dog.share_token == token).options(selectinload(Dog.photos)))
    if not dog:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(request, "owner.html", {"dog": dog, "public": True})
