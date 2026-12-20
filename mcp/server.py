import hashlib
import html
import io
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as day_time, timedelta
from zoneinfo import ZoneInfo

import anyio
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from mcp.server.auth.provider import AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken, TokenError, construct_redirect_uri
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP, Image
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.types import ToolAnnotations
from PIL import Image as Picture, ImageDraw, ImageFont, ImageOps
from sqlalchemy import create_engine, text
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./happytails.db").replace("postgres://", "postgresql+psycopg://", 1).replace("postgresql://", "postgresql+psycopg://", 1)
PUBLIC_URL = (os.getenv("MCP_PUBLIC_URL") or (f"https://{os.getenv('RAILWAY_PUBLIC_DOMAIN')}" if os.getenv("RAILWAY_PUBLIC_DOMAIN") else "http://localhost:8080")).rstrip("/")
PASSWORD = os.getenv("MCP_PASSWORD") or os.getenv("ADMIN_PASSWORD", "")
LOCAL_TZ = ZoneInfo(os.getenv("TIME_ZONE", "America/Toronto"))
URL_EXPIRES_SECONDS = int(os.getenv("S3_URL_EXPIRES_SECONDS", "604800"))
ACCESS_SECONDS = 8 * 3600
REFRESH_SECONDS = 60 * 86400
CODE_SECONDS = 600
REQUEST_SECONDS = 900
TRIES = 5
LOCK_SECONDS = 300
SCOPE = "happytails"
PAGE_MAX = 100
SHEET_MAX = 36
SHEET_COLUMNS = 6
TILE = 256
LABEL_HEIGHT = 30
OTHER_PHOTOS = "SELECT id, filename, content_type, original_key, web_key, thumb_key, width, height, coalesce(taken_at, created_at) AS taken FROM uploads"
DOG_PHOTOS = "SELECT p.id, p.dog_id, d.name AS dog, p.filename, p.content_type, p.original_key, p.web_key, p.thumb_key, p.width, p.height, coalesce(p.taken_at, p.created_at) AS taken FROM dog_photos p JOIN dogs d ON d.id = p.dog_id"
ORIENTATIONS = {
    "landscape": "{p}width > {p}height * 1.1",
    "portrait": "{p}height > {p}width * 1.1",
    "square": "{p}width <= {p}height * 1.1 AND {p}height <= {p}width * 1.1",
}
INSTRUCTIONS = """Happy Tails is a dog boarding place. This server reads its dogs and their photos so you can make designs with them (calendars, collages, posts, web pages).

Photos have a ref: "p123" is a photo of a dog, "o45" is one of the Other photos (people, places, no dog).
Albums are groups of photos the team put together for a purpose (a calendar, a share with an owner); when someone names an album, start from it.
Work fast first, then in full quality:
1. list_dogs, list_albums and list_photos / list_other_photos / get_album to find candidates (metadata only, no pixels).
2. view_photos to look at many photos at once as one small contact sheet, and get_photo to look at one more closely.
3. For the final design use full_url (the original file) or web_url (a 2048 px JPEG). They are signed links that work for 7 days, so a design tool such as Canva can import them by URL. When format is image/heic, use web_url, since most design tools can't open HEIC.
Owner phone numbers and emails are never returned."""

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
s3 = boto3.client(
    "s3",
    endpoint_url=os.getenv("S3_ENDPOINT") or None,
    region_name=os.getenv("S3_REGION", "auto"),
    aws_access_key_id=os.getenv("S3_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY"),
    config=Config(signature_version="s3v4", s3={"addressing_style": os.getenv("S3_URL_STYLE", "virtual")}),
)
bucket = os.getenv("S3_BUCKET", "")
signed_urls = {}
failures = {"count": 0, "locked_until": 0.0}
downloads = ThreadPoolExecutor(max_workers=8)

with engine.begin() as connection:
    connection.execute(text("CREATE TABLE IF NOT EXISTS mcp_clients (client_id VARCHAR(200) PRIMARY KEY, data TEXT NOT NULL)"))
    connection.execute(text("CREATE TABLE IF NOT EXISTS mcp_grants (token_hash VARCHAR(64) PRIMARY KEY, kind VARCHAR(20) NOT NULL, client_id VARCHAR(200) NOT NULL, data TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL)"))
    connection.execute(text("DELETE FROM mcp_grants WHERE expires_at < :now"), {"now": time.time()})


def query(sql: str, **params):
    with engine.connect() as connection:
        return [dict(row._mapping) for row in connection.execute(text(sql), params)]


def execute(sql: str, **params):
    with engine.begin() as connection:
        connection.execute(text(sql), params)


def digest(token: str):
    return hashlib.sha256(token.encode()).hexdigest()


def save_grant(kind: str, token: str, client_id: str, data: dict, seconds: int):
    expires_at = time.time() + seconds
    execute("INSERT INTO mcp_grants (token_hash, kind, client_id, data, expires_at) VALUES (:hash, :kind, :client_id, :data, :expires_at)", hash=digest(token), kind=kind, client_id=client_id, data=json.dumps({**data, "expires_at": expires_at}), expires_at=expires_at)


def load_grant(kind: str, token: str, client_id: str | None = None):
    found = query("SELECT client_id, data FROM mcp_grants WHERE token_hash = :hash AND kind = :kind AND expires_at > :now", hash=digest(token), kind=kind, now=time.time())
    if not found or (client_id and found[0]["client_id"] != client_id):
        return None
    return {**json.loads(found[0]["data"]), "client_id": found[0]["client_id"]}


def drop_grant(token: str):
    execute("DELETE FROM mcp_grants WHERE token_hash = :hash", hash=digest(token))


def issue_tokens(client_id: str, scopes: list[str], resource: str | None):
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    save_grant("access", access, client_id, {"scopes": scopes, "resource": resource}, ACCESS_SECONDS)
    save_grant("refresh", refresh, client_id, {"scopes": scopes, "resource": resource}, REFRESH_SECONDS)
    return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_SECONDS, refresh_token=refresh, scope=" ".join(scopes))


class Provider:
    async def get_client(self, client_id: str):
        found = await anyio.to_thread.run_sync(lambda: query("SELECT data FROM mcp_clients WHERE client_id = :id", id=client_id))
        return OAuthClientInformationFull.model_validate_json(found[0]["data"]) if found else None

    async def register_client(self, client_info: OAuthClientInformationFull):
        await anyio.to_thread.run_sync(lambda: execute("INSERT INTO mcp_clients (client_id, data) VALUES (:id, :data)", id=client_info.client_id, data=client_info.model_dump_json()))

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams):
        request_id = secrets.token_urlsafe(24)
        await anyio.to_thread.run_sync(lambda: save_grant("request", request_id, client.client_id, params.model_dump(mode="json"), REQUEST_SECONDS))
        return f"{PUBLIC_URL}/sign-in?request={request_id}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        data = await anyio.to_thread.run_sync(lambda: load_grant("code", authorization_code, client.client_id))
        return AuthorizationCode(code=authorization_code, **data) if data else None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode):
        await anyio.to_thread.run_sync(lambda: drop_grant(authorization_code.code))
        return await anyio.to_thread.run_sync(lambda: issue_tokens(client.client_id, authorization_code.scopes, authorization_code.resource))

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        data = await anyio.to_thread.run_sync(lambda: load_grant("refresh", refresh_token, client.client_id))
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=data["scopes"], expires_at=int(data["expires_at"]), resource=data["resource"]) if data else None

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]):
        if any(scope not in refresh_token.scopes for scope in scopes):
            raise TokenError("invalid_scope", "Those scopes were not granted")
        await anyio.to_thread.run_sync(lambda: drop_grant(refresh_token.token))
        return await anyio.to_thread.run_sync(lambda: issue_tokens(client.client_id, scopes or refresh_token.scopes, refresh_token.resource))

    async def load_access_token(self, token: str):
        data = await anyio.to_thread.run_sync(lambda: load_grant("access", token))
        return AccessToken(token=token, client_id=data["client_id"], scopes=data["scopes"], expires_at=int(data["expires_at"]), resource=data["resource"]) if data else None

    async def revoke_token(self, token: AccessToken | RefreshToken):
        await anyio.to_thread.run_sync(lambda: drop_grant(token.token))


provider = Provider()
mcp = FastMCP(
    "Happy Tails",
    instructions=INSTRUCTIONS,
    auth_server_provider=provider,
    host="0.0.0.0",
    stateless_http=True,
    auth=AuthSettings(
        issuer_url=PUBLIC_URL,
        resource_server_url=f"{PUBLIC_URL}/mcp",
        validate_token_resource=False,
        client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
        revocation_options=RevocationOptions(enabled=True),
        required_scopes=[SCOPE],
    ),
)


def sign_in_page(request_id: str, client_name: str, error: str = "", status_code: int = 200):
    message = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Connect to Happy Tails</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=Fredoka:wght@600&family=Nunito+Sans:wght@400;700&display=swap" rel="stylesheet">
<style>
body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: #FFF8EF; color: #1D2B36; font: 18px/1.5 "Nunito Sans", system-ui, sans-serif; }}
main {{ width: min(420px, calc(100% - 40px)); }}
h1 {{ font: 600 2rem/1.2 Fredoka, system-ui, sans-serif; margin: 0 0 12px; }}
h1 span {{ color: #1D5470; }}
p {{ color: #5B6770; margin: 0 0 20px; }}
label {{ display: block; font-weight: 700; margin-bottom: 8px; }}
input {{ box-sizing: border-box; width: 100%; min-height: 52px; padding: 0 16px; border: 2px solid #7D8B95; border-radius: 14px; font: inherit; background: #fff; }}
input:focus {{ outline: 3px solid #F4B740; border-color: #1D5470; }}
button {{ margin-top: 16px; width: 100%; min-height: 52px; border: 0; border-radius: 999px; background: #1D5470; color: #fff; font: 700 1rem "Nunito Sans", system-ui, sans-serif; cursor: pointer; }}
.error {{ color: #B3261E; font-weight: 700; }}
</style></head>
<body><main>
<h1>Happy <span>Tails</span></h1>
<p>{html.escape(client_name)} wants to read your dogs and photos. Enter the Happy Tails admin password to allow it.</p>
{message}
<form method="post" action="/sign-in">
<input type="hidden" name="request" value="{html.escape(request_id)}">
<label for="password">Admin password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
<button type="submit">Allow access</button>
</form>
</main></body></html>""", status_code=status_code)


async def pending_request(request_id: str):
    data = await anyio.to_thread.run_sync(lambda: load_grant("request", request_id)) if request_id else None
    client = await provider.get_client(data["client_id"]) if data else None
    return data, (client.client_name or "Claude") if client else "Claude"


@mcp.custom_route("/sign-in", methods=["GET"])
async def sign_in_form(request: Request):
    data, client_name = await pending_request(request.query_params.get("request", ""))
    if not data:
        return HTMLResponse("<p>This sign-in link has expired. Start connecting again from Claude.</p>", status_code=400)
    return sign_in_page(request.query_params["request"], client_name)


@mcp.custom_route("/sign-in", methods=["POST"])
async def sign_in(request: Request):
    form = await request.form()
    request_id, password = str(form.get("request", "")), str(form.get("password", ""))
    data, client_name = await pending_request(request_id)
    if not data:
        return HTMLResponse("<p>This sign-in link has expired. Start connecting again from Claude.</p>", status_code=400)
    if failures["locked_until"] > time.time():
        return sign_in_page(request_id, client_name, "Too many wrong passwords. Try again in a few minutes.", 429)
    if not PASSWORD or not secrets.compare_digest(password.encode(), PASSWORD.encode()):
        failures["count"] += 1
        if failures["count"] >= TRIES:
            failures.update(count=0, locked_until=time.time() + LOCK_SECONDS)
        return sign_in_page(request_id, client_name, "That password is not right.", 401)
    failures["count"] = 0
    code = secrets.token_urlsafe(32)
    grant = {key: data[key] for key in ("code_challenge", "redirect_uri", "redirect_uri_provided_explicitly", "resource")}
    await anyio.to_thread.run_sync(lambda: drop_grant(request_id))
    await anyio.to_thread.run_sync(lambda: save_grant("code", code, data["client_id"], {**grant, "scopes": data["scopes"] or [SCOPE], "subject": "admin"}, CODE_SECONDS))
    return RedirectResponse(construct_redirect_uri(data["redirect_uri"], code=code, state=data["state"]), status_code=302)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request):
    return JSONResponse({"status": "ok"})


def signed(key: str):
    cached = signed_urls.get(key)
    if cached and cached[1] > time.time():
        return cached[0]
    url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=URL_EXPIRES_SECONDS)
    signed_urls[key] = (url, time.time() + URL_EXPIRES_SECONDS / 2)
    return url


def small_picture(thumb_key: str):
    try:
        return s3.get_object(Bucket=bucket, Key=f"minis/{thumb_key.removeprefix('thumbs/')}")["Body"].read()
    except ClientError:
        return s3.get_object(Bucket=bucket, Key=thumb_key)["Body"].read()


def local_day(value: str, end: bool = False):
    day = date.fromisoformat(value) + timedelta(days=1 if end else 0)
    return datetime.combine(day, day_time.min, LOCAL_TZ)


def orientation(width: int, height: int):
    return "landscape" if width > height * 1.1 else "portrait" if height > width * 1.1 else "square"


def taken_on(value):
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return (moment if moment.tzinfo else moment.replace(tzinfo=LOCAL_TZ)).astimezone(LOCAL_TZ).isoformat(timespec="minutes")


def photo_item(row: dict, prefix: str):
    item = {"ref": f"{prefix}{row['id']}"}
    if "dog_id" in row:
        item.update(dog_id=row["dog_id"], dog=row["dog"])
    return {
        **item,
        "taken": taken_on(row["taken"]),
        "width": row["width"],
        "height": row["height"],
        "orientation": orientation(row["width"], row["height"]),
        "filename": row["filename"],
        "format": row["content_type"],
        "preview_url": signed(row["thumb_key"]),
        "web_url": signed(row["web_key"]),
        "full_url": signed(row["original_key"]),
    }


def photo_filters(alias: str, since: str, until: str, shape: str):
    prefix = f"{alias}." if alias else ""
    clauses, params = [], {}
    if since:
        clauses.append(f"coalesce({prefix}taken_at, {prefix}created_at) >= :since")
        params["since"] = local_day(since)
    if until:
        clauses.append(f"coalesce({prefix}taken_at, {prefix}created_at) < :until")
        params["until"] = local_day(until, end=True)
    if shape in ORIENTATIONS:
        clauses.append(ORIENTATIONS[shape].format(p=prefix))
    return clauses, params


def find_photos(ref: str):
    kind, number = ref[:1].lower(), ref[1:]
    if kind == "p" and number.isdigit():
        found = query(f"{DOG_PHOTOS} WHERE p.id = :id", id=int(number))
    elif kind == "o" and number.isdigit():
        found = query(f"{OTHER_PHOTOS} WHERE id = :id", id=int(number))
    else:
        found = []
    return found[0] if found else None


def read_only(title: str):
    return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


@mcp.tool(annotations=read_only("List dogs"))
async def list_dogs(search: str = "", checked_in: bool | None = None, section: str = "") -> dict:
    """List the dogs, with whether each is checked in now, its section, size, stay dates, photo count and cover photo ref.

    search matches part of the name. checked_in true lists only dogs here now, false only dogs away."""
    clauses, params = [], {}
    if search.strip():
        clauses.append("lower(d.name) LIKE :search")
        params["search"] = f"%{search.strip().lower()}%"
    if checked_in is not None:
        clauses.append("d.present = :present")
        params["present"] = checked_in
    if section.strip():
        clauses.append("lower(d.section) = :section")
        params["section"] = section.strip().lower()
    sql = f"""SELECT d.id, d.name, d.section, d.size, d.present, d.arrival, d.departure,
        (SELECT count(*) FROM dog_photos p WHERE p.dog_id = d.id) AS photos,
        coalesce(d.cover_photo_id, (SELECT p.id FROM dog_photos p WHERE p.dog_id = d.id ORDER BY coalesce(p.taken_at, p.created_at), p.id LIMIT 1)) AS cover
        FROM dogs d {'WHERE ' + ' AND '.join(clauses) if clauses else ''} ORDER BY d.present DESC, d.name"""
    rows = await anyio.to_thread.run_sync(lambda: query(sql, **params))
    return {"dogs": [{
        "id": row["id"],
        "name": row["name"],
        "checked_in": bool(row["present"]),
        "section": row["section"],
        "size": row["size"],
        "arrival": str(row["arrival"]) if row["arrival"] else None,
        "departure": str(row["departure"]) if row["departure"] else None,
        "photos": row["photos"],
        "cover_ref": f"p{row['cover']}" if row["cover"] else None,
    } for row in rows]}


@mcp.tool(annotations=read_only("Get a dog"))
async def get_dog(dog_id: int) -> dict:
    """Everything about one dog for a design or a file: name, section, size, stay dates, owner's name, notes (special needs, personality), recent check-ins and its 12 newest photos.

    Owner phone and email are not returned."""
    def load():
        dogs = query("SELECT id, name, section, size, present, arrival, departure, owner_name, notes, cover_photo_id FROM dogs WHERE id = :id", id=dog_id)
        if not dogs:
            return None
        photos = query(f"{DOG_PHOTOS} WHERE p.dog_id = :id ORDER BY taken DESC, p.id DESC LIMIT 12", id=dog_id)
        total = query("SELECT count(*) AS total FROM dog_photos WHERE dog_id = :id", id=dog_id)[0]["total"]
        visits = query("SELECT action, person, created_at FROM dog_visits WHERE dog_id = :id ORDER BY id DESC LIMIT 5", id=dog_id)
        return dogs[0], photos, total, visits
    loaded = await anyio.to_thread.run_sync(load)
    if not loaded:
        raise ValueError(f"No dog with id {dog_id}")
    dog, photos, total, visits = loaded
    return {
        "id": dog["id"],
        "name": dog["name"],
        "checked_in": bool(dog["present"]),
        "section": dog["section"],
        "size": dog["size"],
        "arrival": str(dog["arrival"]) if dog["arrival"] else None,
        "departure": str(dog["departure"]) if dog["departure"] else None,
        "owner_name": dog["owner_name"],
        "notes": dog["notes"],
        "cover_ref": f"p{dog['cover_photo_id']}" if dog["cover_photo_id"] else None,
        "photo_count": total,
        "recent_visits": [{"action": visit["action"], "by": visit["person"], "at": taken_on(visit["created_at"])} for visit in visits],
        "newest_photos": [photo_item(photo, "p") for photo in photos],
    }


@mcp.tool(annotations=read_only("List dog photos"))
async def list_photos(dog_id: int | None = None, checked_in: bool | None = None, since: str = "", until: str = "", orientation: str = "", limit: int = 40, offset: int = 0) -> dict:
    """List dog photos, newest first, with a fast preview_url (720 px) and full quality links (web_url 2048 px, full_url original).

    dog_id limits to one dog; checked_in true limits to dogs here now. since and until are dates (YYYY-MM-DD) on the day the photo was taken.
    orientation is landscape, portrait or square. Use limit (up to 100) and offset to page. To look at the photos, pass their refs to view_photos."""
    clauses, params = photo_filters("p", since, until, orientation)
    if dog_id is not None:
        clauses.append("p.dog_id = :dog_id")
        params["dog_id"] = dog_id
    if checked_in is not None:
        clauses.append("d.present = :present")
        params["present"] = checked_in
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"{DOG_PHOTOS} {where} ORDER BY taken DESC, p.id DESC LIMIT :limit OFFSET :offset"
    count_sql = f"SELECT count(*) AS total FROM dog_photos p JOIN dogs d ON d.id = p.dog_id {where}"
    size = max(1, min(limit, PAGE_MAX))
    rows, total = await anyio.to_thread.run_sync(lambda: (query(sql, **params, limit=size, offset=max(0, offset)), query(count_sql, **params)[0]["total"]))
    return {"total": total, "offset": max(0, offset), "photos": [photo_item(row, "p") for row in rows]}


@mcp.tool(annotations=read_only("List other photos"))
async def list_other_photos(since: str = "", until: str = "", orientation: str = "", limit: int = 40, offset: int = 0) -> dict:
    """List the Other photos (people, the grounds, anything kept without a dog), newest first, with preview and full quality links.

    since and until are dates (YYYY-MM-DD). orientation is landscape, portrait or square. Use limit (up to 100) and offset to page."""
    clauses, params = photo_filters("", since, until, orientation)
    where = " AND ".join(["status = 'kept'", *clauses])
    size = max(1, min(limit, PAGE_MAX))
    rows, total = await anyio.to_thread.run_sync(lambda: (
        query(f"{OTHER_PHOTOS} WHERE {where} ORDER BY taken DESC, id DESC LIMIT :limit OFFSET :offset", **params, limit=size, offset=max(0, offset)),
        query(f"SELECT count(*) AS total FROM uploads WHERE {where}", **params)[0]["total"],
    ))
    return {"total": total, "offset": max(0, offset), "photos": [photo_item(row, "o") for row in rows]}


def album_refs(album_id: int):
    return [f"p{row['photo_id']}" if row["photo_id"] else f"o{row['upload_id']}" for row in query("SELECT photo_id, upload_id FROM album_items WHERE album_id = :id ORDER BY position, id", id=album_id)]


@mcp.tool(annotations=read_only("List albums"))
async def list_albums(search: str = "") -> dict:
    """List the albums, newest first, with name, description, who made it, photo count and cover photo ref. search matches part of the name or description."""
    clauses, params = [], {}
    if search.strip():
        clauses.append("(lower(a.name) LIKE :search OR lower(a.description) LIKE :search)")
        params["search"] = f"%{search.strip().lower()}%"
    sql = f"""SELECT a.id, a.name, a.description, a.created_by, a.created_at,
        (SELECT count(*) FROM album_items i WHERE i.album_id = a.id) AS photos,
        (SELECT coalesce('p' || i.photo_id, 'o' || i.upload_id) FROM album_items i WHERE i.album_id = a.id ORDER BY i.position, i.id LIMIT 1) AS cover
        FROM albums a {'WHERE ' + ' AND '.join(clauses) if clauses else ''} ORDER BY a.created_at DESC, a.id DESC"""
    rows = await anyio.to_thread.run_sync(lambda: query(sql, **params))
    return {"albums": [{
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "made_by": row["created_by"],
        "created": taken_on(row["created_at"]),
        "photos": row["photos"],
        "cover_ref": row["cover"],
    } for row in rows]}


@mcp.tool(annotations=read_only("Get an album"))
async def get_album(album_id: int, limit: int = 100, offset: int = 0) -> dict:
    """One album with its photos in the album's order, each with a fast preview_url and full quality links (web_url 2048 px, full_url original). Use limit (up to 100) and offset to page."""
    def load():
        albums = query("SELECT id, name, description, created_by, created_at FROM albums WHERE id = :id", id=album_id)
        if not albums:
            raise ValueError(f"No album with id {album_id}")
        refs = album_refs(album_id)
        page = refs[max(0, offset):max(0, offset) + max(1, min(limit, PAGE_MAX))]
        return albums[0], len(refs), [(ref, find_photos(ref)) for ref in page]
    album, total, rows = await anyio.to_thread.run_sync(load)
    return {
        "id": album["id"],
        "name": album["name"],
        "description": album["description"],
        "made_by": album["created_by"],
        "created": taken_on(album["created_at"]),
        "total": total,
        "offset": max(0, offset),
        "photos": [photo_item(row, ref[:1]) for ref, row in rows if row],
    }


@mcp.tool(annotations=read_only("View photos"))
async def view_photos(refs: list[str] | None = None, dog_id: int | None = None, album_id: int | None = None):
    """Look at up to 36 photos at once as one small contact sheet, each tile labelled with its ref. This is the fast way to choose photos.

    Pass refs (like "p12" or "o4") from the list tools, a dog_id to see that dog's newest photos, or an album_id to see the album's first 36."""
    def build():
        if refs:
            rows = [(ref, find_photos(ref)) for ref in refs[:SHEET_MAX]]
        elif dog_id is not None:
            rows = [(f"p{row['id']}", row) for row in query(f"{DOG_PHOTOS} WHERE p.dog_id = :id ORDER BY taken DESC, p.id DESC LIMIT :limit", id=dog_id, limit=SHEET_MAX)]
        elif album_id is not None:
            rows = [(ref, find_photos(ref)) for ref in album_refs(album_id)[:SHEET_MAX]]
        else:
            raise ValueError("Pass refs, a dog_id or an album_id")
        rows = [(ref, row) for ref, row in rows if row]
        if not rows:
            raise ValueError("None of those photos exist")
        pictures = list(downloads.map(lambda pair: small_picture(pair[1]["thumb_key"]), rows))
        columns = min(SHEET_COLUMNS, len(rows))
        sheet = Picture.new("RGB", (columns * TILE, -(-len(rows) // columns) * (TILE + LABEL_HEIGHT)), "#FFF8EF")
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default(size=20)
        for index, ((ref, row), data) in enumerate(zip(rows, pictures)):
            tile = ImageOps.contain(Picture.open(io.BytesIO(data)).convert("RGB"), (TILE - 8, TILE - 8))
            left, top = (index % columns) * TILE, (index // columns) * (TILE + LABEL_HEIGHT)
            sheet.paste(tile, (left + (TILE - tile.width) // 2, top + (TILE - tile.height) // 2))
            draw.text((left + TILE // 2, top + TILE + LABEL_HEIGHT // 2), ref, fill="#1D2B36", font=font, anchor="mm")
        buffer = io.BytesIO()
        sheet.save(buffer, "JPEG", quality=80, optimize=True)
        return buffer.getvalue(), [ref for ref, _ in rows]
    data, shown = await anyio.to_thread.run_sync(build)
    return [Image(data=data, format="jpeg"), f"Showing {len(shown)} photos, left to right and top to bottom: {', '.join(shown)}. Use get_photo for a closer look or list_photos for their full quality links."]


@mcp.tool(annotations=read_only("Get a photo"))
async def get_photo(ref: str):
    """Look at one photo more closely (720 px) and get its details and links: preview_url, web_url (2048 px JPEG) and full_url (the original file, best for print and final designs)."""
    def load():
        row = find_photos(ref)
        if not row:
            raise ValueError(f"No photo with ref {ref}")
        return row, s3.get_object(Bucket=bucket, Key=row["thumb_key"])["Body"].read()
    row, data = await anyio.to_thread.run_sync(load)
    return [Image(data=data, format="jpeg"), json.dumps(photo_item(row, ref[:1].lower()))]


app = mcp.streamable_http_app()
