import hashlib
import io
import os
import re
import secrets
from datetime import date
from itertools import groupby
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

from app import storage
from app.db import Base, Dog, Photo, SessionLocal, engine

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")
VARIANT_SIZES = {"web": 2048, "thumb": 720}
SIZES = ["Small", "Medium", "Large"]
ASSET_VERSION = hashlib.sha1(b"".join(path.read_bytes() for path in sorted(STATIC_DIR.iterdir()))).hexdigest()[:10]

Base.metadata.create_all(engine)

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


def render_variants(data: bytes):
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    rgb = image.convert("RGB")
    variants = {}
    for name, size in VARIANT_SIZES.items():
        resized = rgb.copy()
        resized.thumbnail((size, size), Image.LANCZOS)
        buffer = io.BytesIO()
        resized.save(buffer, "JPEG", quality=85, optimize=True, progressive=True)
        variants[name] = buffer.getvalue()
    return image.width, image.height, variants


def add_photo(dog: Dog, data: bytes, filename: str, content_type: str, db: Session):
    try:
        width, height, variants = render_variants(data)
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
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.section, Dog.name)).all()
    sections = [(section or "No section yet", list(group)) for section, group in groupby(dogs, key=lambda dog: dog.section)]
    return templates.TemplateResponse(request, "index.html", {"sections": sections, "total": len(dogs)})


@app.get("/upload", dependencies=[Depends(require_admin)])
def upload_picker(request: Request, db: Session = Depends(get_db)):
    dogs = db.scalars(select(Dog).options(selectinload(Dog.photos)).order_by(Dog.name)).all()
    return templates.TemplateResponse(request, "upload.html", {"dogs": dogs})


@app.get("/dogs/new", dependencies=[Depends(require_admin)])
def new_dog(request: Request, db: Session = Depends(get_db)):
    sections = db.scalars(select(Dog.section).where(Dog.section != "").distinct().order_by(Dog.section)).all()
    return templates.TemplateResponse(request, "new_dog.html", {"sections": sections, "sizes": SIZES})


@app.post("/dogs", dependencies=[Depends(require_admin)])
def create_dog(name: str = Form(...), section: str = Form(""), size: str = Form(""), photo: UploadFile | None = None, db: Session = Depends(get_db)):
    dog = Dog(name=name.strip()[:120], section=section.strip()[:80], size=size if size in SIZES else "", share_token=secrets.token_urlsafe(16), arrival=date.today())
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
    sections = db.scalars(select(Dog.section).where(Dog.section != "").distinct().order_by(Dog.section)).all()
    return templates.TemplateResponse(request, "edit_dog.html", {"dog": get_dog(dog_id, db), "sections": sections, "sizes": SIZES})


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
    dog.section = section.strip()[:80]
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
