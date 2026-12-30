import hashlib
import html
import io
import json
import os
import secrets
import time
from contextvars import ContextVar
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as day_time, timedelta
from zoneinfo import ZoneInfo

import anyio
import board_core as board
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken, TokenError, construct_redirect_uri
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP, Image
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from PIL import Image as Picture, ImageCms, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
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
PREVIEW_SIZE = 720
HD_SIZE = 2048
HD_BYTES = 3_500_000
OTHER_PHOTOS = "SELECT id, filename, content_type, original_key, web_key, thumb_key, width, height, coalesce(taken_at, created_at) AS taken FROM uploads"
DOG_PHOTOS = "SELECT p.id, p.dog_id, d.name AS dog, p.liked, p.filename, p.content_type, p.original_key, p.web_key, p.thumb_key, p.width, p.height, coalesce(p.taken_at, p.created_at) AS taken FROM dog_photos p JOIN dogs d ON d.id = p.dog_id"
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
   For a landscape to put behind a design, use list_other_photos with backgrounds true: trees, snow, sky and places with no dogs or people.
2. view_photos to look at many photos at once as one small contact sheet, and get_photo to look at one more closely.
3. For the final design use full_url (the original file) or web_url (a 2048 px JPEG). They are signed links that work for 7 days, so a design tool such as Canva can import them by URL. When format is image/heic, use web_url, since most design tools can't open HEIC. When you can't open those links from where you work, get_photo sends the pixels of the original here: size for a bigger picture, crop for one part of it (an eye, a face) at full detail.
Owner phone numbers and emails are never returned.

It also runs the feeding board, the app's main screen, and the crew's Kanban of responsibilities. The crew talk and you keep both up to date:
- The feeding board works in rounds by the clock (Happy Tails time): a morning round and an evening round (by default from 5 AM and from 1 PM; get_board shows the times), each with every dog that eats in it back to To feed. Leave day and meal out to work on the round happening now.
- get_board shows each spot (Holiday Room, #2, Husky Yard…) with its kennel cards for one meal: what each dog eats now, where it is kept (FR fridge, F1 pantry, F2 to F5, F6 freezer backup of the FR) and its state, To feed (pending), Ready to carry (ready) or Fed (fed).
- set_feeding_status moves cards as they say it: "Seven is ready" is ready, "Seven ate" or "done" is fed. Several dogs go in one call.
- Each time a dog served from the FR is fed, one portion moves from F6 to FR. get_board lists them under restock; remind the crew, and call mark_restocked when they say it's done.
- set_feeding_sheet keeps what each dog eats with the amount for ONE meal and the meal (am or pm) on every line. Never store "x2": "1 patty x2" is one full patty each meal; "2 cups x2" is read as the day's total, so 1 cup each meal, until Lisa confirms. Put anything not yet confirmed in unsure, so the card shows Check with Lisa.
- Blue flags show by themselves on the day a dog goes home. Other flag colors copy the paper tabs on the cards.
- get_in_out lists arrivals and departures by time, with where each arriving dog goes, where each leaving dog is, and notes. Set times and the arrival spot with update_board_card (arrives_at, goes_home_at, goes_to) and leave notes with add_in_out_note.
- Every change on the boards is logged with who made it (yours show as Claude). The app outlines changed cards in blue for each person until they mark them reviewed. list_board_changes shows them; mark_changes_reviewed clears them for one person when that person says they've seen them.
- get_shifts and set_shift run the volunteer schedule (sign up, check in, check out). A Kanban task can carry an assignee, the volunteer's name.
- The Kanban has three columns, todo, doing and done, each in priority order (rank 1 goes first). Put what has to happen first at the top, with the reason in its note: list_tasks, add_task, update_task (column and position), delete_task.
- The Kanban turns over with the feeding rounds: Done only shows what was finished this round (the rest stays in the round history), tasks that repeat (repeat am, pm or both) come back to todo on their own each time their round starts, and unfinished tasks carry a "carried" tag like From this morning or From yesterday.
Dog arguments take an id or a name. When a name matches two dogs, the error lists them; ask which one before you go on."""

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
board.CONNECT = engine.connect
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
acting = ContextVar("acting", default={"name": "", "role": "owner", "by": "Claude"})

with engine.begin() as connection:
    connection.execute(text("CREATE TABLE IF NOT EXISTS mcp_clients (client_id VARCHAR(200) PRIMARY KEY, data TEXT NOT NULL)"))
    connection.execute(text("CREATE TABLE IF NOT EXISTS mcp_grants (token_hash VARCHAR(64) PRIMARY KEY, kind VARCHAR(20) NOT NULL, client_id VARCHAR(200) NOT NULL, data TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL)"))
    connection.execute(text("DELETE FROM mcp_grants WHERE expires_at < :now"), {"now": time.time()})
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS arrived_at TIMESTAMP WITH TIME ZONE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS left_at TIMESTAMP WITH TIME ZONE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS feeding_text TEXT NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS board_order INTEGER NOT NULL DEFAULT 0"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS arrival_was DATE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS departure_was DATE"))
    connection.execute(text("ALTER TABLE dogs ADD COLUMN IF NOT EXISTS flag_notes TEXT NOT NULL DEFAULT ''"))
    connection.execute(text("ALTER TABLE uploads ADD COLUMN IF NOT EXISTS background BOOLEAN"))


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


def issue_tokens(client_id: str, scopes: list[str], resource: str | None, subject):
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    save_grant("access", access, client_id, {"scopes": scopes, "resource": resource, "subject": subject}, ACCESS_SECONDS)
    save_grant("refresh", refresh, client_id, {"scopes": scopes, "resource": resource, "subject": subject}, REFRESH_SECONDS)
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
        data = await anyio.to_thread.run_sync(lambda: load_grant("code", authorization_code.code, client.client_id))
        await anyio.to_thread.run_sync(lambda: drop_grant(authorization_code.code))
        return await anyio.to_thread.run_sync(lambda: issue_tokens(client.client_id, authorization_code.scopes, authorization_code.resource, (data or {}).get("subject", "admin")))

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        data = await anyio.to_thread.run_sync(lambda: load_grant("refresh", refresh_token, client.client_id))
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=data["scopes"], expires_at=int(data["expires_at"]), resource=data["resource"]) if data else None

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]):
        if any(scope not in refresh_token.scopes for scope in scopes):
            raise TokenError("invalid_scope", "Those scopes were not granted")
        data = await anyio.to_thread.run_sync(lambda: load_grant("refresh", refresh_token.token, client.client_id))
        await anyio.to_thread.run_sync(lambda: drop_grant(refresh_token.token))
        return await anyio.to_thread.run_sync(lambda: issue_tokens(client.client_id, scopes or refresh_token.scopes, refresh_token.resource, (data or {}).get("subject", "admin")))

    async def load_access_token(self, token: str):
        data = await anyio.to_thread.run_sync(lambda: load_grant("access", token))
        subject = str((data or {}).get("subject", ""))
        if subject.startswith("person:") and not await anyio.to_thread.run_sync(lambda: query("SELECT 1 FROM people WHERE id = :id AND active", id=int(subject[7:]))):
            return None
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
<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=Poppins:wght@400;600;700&display=swap" rel="stylesheet">
<style>
body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: #F7F3EC; color: #2B2D29; font: 17px/1.5 Poppins, system-ui, sans-serif; }}
main {{ width: min(420px, calc(100% - 40px)); }}
h1 {{ font: 600 2rem/1.2 Poppins, system-ui, sans-serif; margin: 0 0 12px; }}
h1 span {{ color: #2F4A3C; }}
p {{ color: #5B6770; margin: 0 0 20px; }}
label {{ display: block; font-weight: 700; margin-bottom: 8px; }}
input {{ box-sizing: border-box; width: 100%; min-height: 52px; padding: 0 16px; border: 2px solid #7D8B95; border-radius: 14px; font: inherit; background: #fff; }}
input:focus {{ outline: 3px solid #C4A06A; border-color: #2F4A3C; }}
button {{ margin-top: 16px; width: 100%; min-height: 52px; border: 0; border-radius: 10px; background: #2F4A3C; color: #fff; font: 600 1rem Poppins, system-ui, sans-serif; cursor: pointer; }}
.error {{ color: #B3261E; font-weight: 700; }}
</style></head>
<body><main>
<h1>Happy <span>Tails</span></h1>
<p>{html.escape(client_name)} wants to read the dogs and photos and keep the feeding board and tasks up to date for you. Sign in the way you sign in to the Happy Tails app: your name and PIN, or, for admins, your email and password. What it changes is saved with your name.</p>
{message}
<form method="post" action="/sign-in">
<input type="hidden" name="request" value="{html.escape(request_id)}">
<label for="login">Your name or email</label>
<input id="login" name="login" autocomplete="username" autocapitalize="words" autofocus>
<label for="password" style="margin-top: 16px">PIN or password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required>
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
    request_id, password, login = str(form.get("request", "")), str(form.get("password", "")), " ".join(str(form.get("login", "")).split())
    data, client_name = await pending_request(request_id)
    if not data:
        return HTMLResponse("<p>This sign-in link has expired. Start connecting again from Claude.</p>", status_code=400)
    if failures["locked_until"] > time.time():
        return sign_in_page(request_id, client_name, "Too many wrong tries. Try again in a few minutes.", 429)
    people = await anyio.to_thread.run_sync(lambda: query("SELECT id, name, role, pin_hash, password_hash, locked_until FROM people WHERE active AND " + ("lower(email) = lower(:login) AND role IN ('admin', 'owner')" if "@" in login else "lower(name) = lower(:login) AND pin_hash <> ''"), login=login)) if login else []
    person = people[0] if len(people) == 1 else None
    if person and person["locked_until"] and person["locked_until"].timestamp() > time.time():
        return sign_in_page(request_id, client_name, "Too many wrong tries. Wait 5 minutes and try again.", 429)
    stored = (person or {}).get("password_hash" if "@" in login else "pin_hash") or ""
    salt, _, hashed = stored.partition("$")
    if person and hashed and secrets.compare_digest(hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex(), hashed):
        subject = f"person:{person['id']}"
        await anyio.to_thread.run_sync(lambda: execute("UPDATE people SET failed_attempts = 0, locked_until = NULL WHERE id = :id", id=person["id"]))
    elif not login and PASSWORD and secrets.compare_digest(password.encode(), PASSWORD.encode()):
        subject = "admin"
    else:
        if person:
            await anyio.to_thread.run_sync(lambda: execute("UPDATE people SET failed_attempts = CASE WHEN failed_attempts + 1 >= :tries THEN 0 ELSE failed_attempts + 1 END, locked_until = CASE WHEN failed_attempts + 1 >= :tries THEN now() + make_interval(secs => :lock) ELSE locked_until END WHERE id = :id", id=person["id"], tries=TRIES, lock=LOCK_SECONDS))
        else:
            failures["count"] += 1
            if failures["count"] >= TRIES:
                failures.update(count=0, locked_until=time.time() + LOCK_SECONDS)
        return sign_in_page(request_id, client_name, "Two people have that name, so ask an admin to tell you apart on People." if len(people) > 1 else "That didn't work. Check your name or email and your PIN or password.", 401)
    failures["count"] = 0
    code = secrets.token_urlsafe(32)
    grant = {key: data[key] for key in ("code_challenge", "redirect_uri", "redirect_uri_provided_explicitly", "resource")}
    await anyio.to_thread.run_sync(lambda: drop_grant(request_id))
    await anyio.to_thread.run_sync(lambda: save_grant("code", code, data["client_id"], {**grant, "scopes": data["scopes"] or [SCOPE], "subject": subject}, CODE_SECONDS))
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
        item.update(dog_id=row["dog_id"], dog=row["dog"], preferred=row.get("liked", False))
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
        (SELECT count(*) FROM dog_photos p WHERE p.dog_id = d.id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL) AS photos,
        coalesce(d.cover_photo_id, (SELECT p.id FROM dog_photos p WHERE p.dog_id = d.id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL ORDER BY coalesce(p.taken_at, p.created_at), p.id LIMIT 1)) AS cover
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
        photos = query(f"{DOG_PHOTOS} WHERE p.dog_id = :id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL ORDER BY taken DESC, p.id DESC LIMIT 12", id=dog_id)
        total = query("SELECT count(*) AS total FROM dog_photos p WHERE p.dog_id = :id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL", id=dog_id)[0]["total"]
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
async def list_photos(dog_id: int | None = None, checked_in: bool | None = None, preferred: bool | None = None, since: str = "", until: str = "", orientation: str = "", limit: int = 40, offset: int = 0) -> dict:
    """List dog photos, newest first, with a fast preview_url (720 px) and full quality links (web_url 2048 px, full_url original).

    dog_id limits to one dog; checked_in true limits to dogs here now. preferred true limits to photos liked by the owner or an admin (use these first in designs and posts). since and until are dates (YYYY-MM-DD) on the day the photo was taken.
    orientation is landscape, portrait or square. Use limit (up to 100) and offset to page. To look at the photos, pass their refs to view_photos."""
    clauses, params = photo_filters("p", since, until, orientation)
    clauses.append("p.archived_at IS NULL AND p.quality_hidden_at IS NULL")
    if dog_id is not None:
        clauses.append("p.dog_id = :dog_id")
        params["dog_id"] = dog_id
    if preferred is not None:
        clauses.append("p.liked = :preferred")
        params["preferred"] = preferred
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
async def list_other_photos(since: str = "", until: str = "", orientation: str = "", limit: int = 40, offset: int = 0, backgrounds: bool = False) -> dict:
    """List the Other photos (people, the grounds, anything kept without a dog), newest first, with preview and full quality links.

    since and until are dates (YYYY-MM-DD). orientation is landscape, portrait or square. Use limit (up to 100) and offset to page.
    backgrounds true lists only the Backgrounds: landscapes, trees, snow and sky with no dogs or people, to put behind a design or a post."""
    clauses, params = photo_filters("", since, until, orientation)
    where = " AND ".join(["background AND archived_at IS NULL" if backgrounds else "status = 'kept'", *clauses])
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
            rows = [(f"p{row['id']}", row) for row in query(f"{DOG_PHOTOS} WHERE p.dog_id = :id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL ORDER BY taken DESC, p.id DESC LIMIT :limit", id=dog_id, limit=SHEET_MAX)]
        elif album_id is not None:
            rows = [(ref, find_photos(ref)) for ref in album_refs(album_id)[:SHEET_MAX]]
        else:
            raise ValueError("Pass refs, a dog_id or an album_id")
        rows = [(ref, row) for ref, row in rows if row]
        if not rows:
            raise ValueError("None of those photos exist")
        pictures = list(downloads.map(lambda pair: small_picture(pair[1]["thumb_key"]), rows))
        columns = min(SHEET_COLUMNS, len(rows))
        sheet = Picture.new("RGB", (columns * TILE, -(-len(rows) // columns) * (TILE + LABEL_HEIGHT)), "#F7F3EC")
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


def large_picture(row: dict, crop: list[float] | None, size: int):
    try:
        picture = Picture.open(io.BytesIO(s3.get_object(Bucket=bucket, Key=row["original_key"])["Body"].read()))
    except UnidentifiedImageError:
        picture = Picture.open(io.BytesIO(s3.get_object(Bucket=bucket, Key=row["web_key"])["Body"].read()))
    profile = picture.info.get("icc_profile")
    picture = ImageOps.exif_transpose(picture)
    if crop:
        left, top, right, bottom = crop
        picture = picture.crop((round(left * picture.width), round(top * picture.height), round(right * picture.width), round(bottom * picture.height)))
    picture.thumbnail((size, size), Picture.LANCZOS)
    if profile and picture.mode == "RGB":
        picture = ImageCms.profileToProfile(picture, ImageCms.ImageCmsProfile(io.BytesIO(profile)), ImageCms.createProfile("sRGB"))
    picture = picture.convert("RGB")
    for quality in (95, 90, 84, 76):
        buffer = io.BytesIO()
        picture.save(buffer, "JPEG", quality=quality, subsampling=0)
        if buffer.tell() <= HD_BYTES:
            break
    return buffer.getvalue(), picture.size


@mcp.tool(annotations=read_only("Get a photo"))
async def get_photo(ref: str, size: int = PREVIEW_SIZE, crop: list[float] | None = None):
    """Look at one photo more closely and get its details and links: preview_url, web_url (2048 px JPEG) and full_url (the original file, best for print and final designs).

    By default it is the fast 720 px preview. For a final design made from these pixels, pass size, the longest side you need, up to 2048.
    crop takes only one part of the photo at the original's full detail, as [left, top, right, bottom] from 0 to 1, like [0.4, 0.2, 0.6, 0.35] for the eyes. A photo is never enlarged, so a small crop can come back smaller than size.
    With crop or a size over 720 the picture comes from the original file, without the gallery's automatic light and color correction that the preview may have."""
    if not 1 <= size <= HD_SIZE:
        raise ValueError(f"size goes from 1 to {HD_SIZE}")
    if crop and not (len(crop) == 4 and 0 <= crop[0] < crop[2] <= 1 and 0 <= crop[1] < crop[3] <= 1):
        raise ValueError("crop is [left, top, right, bottom] from 0 to 1")
    def load():
        row = find_photos(ref)
        if not row:
            raise ValueError(f"No photo with ref {ref}")
        if crop or size > PREVIEW_SIZE:
            data, (width, height) = large_picture(row, crop or None, size)
            return row, data, {"shown_width": width, "shown_height": height}
        return row, s3.get_object(Bucket=bucket, Key=row["thumb_key"])["Body"].read(), {}
    row, data, shown = await anyio.to_thread.run_sync(load)
    return [Image(data=data, format="jpeg"), json.dumps({**photo_item(row, ref[:1].lower()), **shown})]


def writes(title: str, destructive: bool = False):
    return ToolAnnotations(title=title, readOnlyHint=False, destructiveHint=destructive, idempotentHint=not destructive, openWorldHint=False)


def on_board(work):
    token = get_access_token()
    def run():
        with engine.begin() as connection:
            found = connection.execute(text("SELECT data FROM mcp_grants WHERE token_hash = :hash AND kind = 'access'"), {"hash": digest(token.token)}).scalar() if token else None
            subject = str(json.loads(found).get("subject", "")) if found else ""
            person = connection.execute(text("SELECT name, role FROM people WHERE id = :id AND active"), {"id": int(subject[7:])}).mappings().first() if subject.startswith("person:") else None
            if subject.startswith("person:") and not person:
                raise ValueError("This connection belongs to someone who is no longer active. Ask an admin.")
            acting.set({"name": person["name"], "role": person["role"], "by": f"{person['name']} via Claude"} if person else {"name": "", "role": "owner", "by": "Claude"})
            return work(connection)
    return anyio.to_thread.run_sync(run)


def board_view(connection, day: str, meal: str):
    chosen, chosen_meal = board.resolve_round(day, meal, LOCAL_TZ)
    found = board.build_board(connection, chosen, chosen_meal)
    for lane in found["zones"]:
        for card in lane["cards"]:
            card.pop("thumb_key", None)
    return found


class FeedLine(BaseModel):
    meal: str = Field(description="am for the morning meal, pm for the evening meal")
    amount: str = Field(description="How much for THIS meal only, like 1 cup, 1 patty, 1/2 bag. Never x2.")
    what: str = Field("", description="What it is: kibble, raw patty, can, pill, vitamin, 4CYTE…")
    spot: str = Field("", description="Where it's kept: FR, F1, F2, F3, F4, F5, F6, or a place like Under the desk")
    kind: str = Field("food", description="food, medicine or extra")
    note: str = Field("", description="How to give it, like mix into the food bag")
    unsure: str = Field("", description="What still needs confirming with Lisa; leave empty when confirmed")


@mcp.tool(annotations=read_only("Get the feeding board"))
async def get_board(day: str = "", meal: str = "") -> dict:
    """The feeding board for one meal: every spot with its kennel cards, what each dog eats now, its state (pending, ready, fed), who goes home today, the F6 to FR restock list and the counts.

    Leave day and meal out for the round happening now. day is YYYY-MM-DD, today, tomorrow or yesterday; meal is am or pm."""
    return await on_board(lambda connection: board_view(connection, day, meal))


@mcp.tool(annotations=writes("Move feeding cards"))
async def set_feeding_status(dogs: list[str], status: str, meal: str = "", day: str = "", note: str | None = None) -> dict:
    """Move one or more dogs' cards for a meal: status pending (To feed), ready (Ready to carry) or fed (Fed). dogs are ids or names.

    note, when given, replaces the card's note for this meal (like "left half"). Returns the board after the change."""
    def work(connection):
        ids = [board.find_dog(connection, dog) for dog in dogs]
        board.set_status(connection, *board.resolve_round(day, meal, LOCAL_TZ), ids, status, acting.get()["by"], note=note)
        return board_view(connection, day, meal)
    return await on_board(work)


@mcp.tool(annotations=writes("Mark F6 to FR restocked"))
async def mark_restocked(dogs: list[str] | None = None, meal: str = "", day: str = "") -> dict:
    """Record that a portion was moved from the F6 freezer to the FR fridge for these dogs (or for everyone waiting, when dogs is left out). Returns the restock list that is still waiting."""
    def work(connection):
        ids = [board.find_dog(connection, dog) for dog in dogs] if dogs else None
        board.set_restocked(connection, *board.resolve_round(day, meal, LOCAL_TZ), ids, acting.get()["by"])
        return {"still_to_move": board_view(connection, day, meal)["restock"]}
    return await on_board(work)


@mcp.tool(annotations=read_only("Get a feeding sheet"))
async def get_feeding_sheet(dog: str) -> dict:
    """What one dog eats, every line with its meal, amount for that meal, where it's kept and anything still to confirm, plus its spot, flags, go-home date and what to always remember."""
    def work(connection):
        dog_id = board.find_dog(connection, dog)
        info = board.rows(connection, "SELECT id, name, section, flags, feed_note, eats_last, arrival, departure, present FROM dogs WHERE id = :id", id=dog_id)[0]
        return {
            "dog_id": info["id"], "name": info["name"], "zone": info["section"] or None, "flags": board.flag_list(info["flags"]),
            "always_remember": info["feed_note"], "eats_last": bool(info["eats_last"]), "checked_in": bool(info["present"]),
            "arrived": str(info["arrival"]) if info["arrival"] else None, "goes_home": str(info["departure"]) if info["departure"] else None,
            "lines": [{key: item[key] for key in ("meal", "kind", "spot", "amount", "what", "note", "unsure")} for item in board.sheet(connection, dog_id)],
        }
    return await on_board(work)


@mcp.tool(annotations=writes("Write a feeding sheet", destructive=True))
async def set_feeding_sheet(dog: str, lines: list[FeedLine], always_remember: str | None = None, eats_last: bool | None = None) -> dict:
    """Replace what one dog eats with these lines. Read get_feeding_sheet first and send every line that should stay, since lines you leave out are removed.

    Each line is one thing for one meal, with the amount for that meal. always_remember is the note shown on the card (like pill first, food an hour later); eats_last puts the dog at the end of its spot."""
    def work(connection):
        dog_id = board.find_dog(connection, dog)
        board.set_sheet(connection, dog_id, [line.model_dump() for line in lines], feed_note=always_remember, eats_last=eats_last, by=acting.get()["by"])
        return {"dog_id": dog_id, "lines": [{key: item[key] for key in ("meal", "kind", "spot", "amount", "what", "note", "unsure")} for item in board.sheet(connection, dog_id)]}
    return await on_board(work)


@mcp.tool(annotations=writes("Update a kennel card"))
async def update_board_card(dog: str, zone: str | None = None, flags: list[str] | None = None, goes_home: str | None = None, goes_home_at: str | None = None, arrived: str | None = None, arrives_at: str | None = None, goes_to: str | None = None, always_remember: str | None = None, eats_last: bool | None = None, checked_in: bool | None = None) -> dict:
    """Change a dog's card: its spot on the board (zone, a new name adds a spot), its paper flag colors (blue, lavender, pink, orange, green, yellow; the list replaces the old one), goes_home and arrived dates (YYYY-MM-DD, empty to clear), goes_home_at and arrives_at times (like 7:15 AM or 17:45, empty to clear), always_remember, eats_last, or checked_in (false takes it off the board). Only what you pass changes.

    Times decide the rounds on those days: a dog arriving after the evening round starts only shows in the evening, and a dog going home before 5 PM (FEEDING_EVENING_IF_LEAVING_FROM) skips the evening round."""
    def work(connection):
        dog_id = board.find_dog(connection, dog)
        board.update_dog(connection, dog_id, zone=zone, flags=flags, departure=goes_home, arrival=arrived, feed_note=always_remember, eats_last=eats_last, checked_in=checked_in, arrival_time=arrives_at, departure_time=goes_home_at, arrival_spot=goes_to, by=acting.get()["by"])
        info = board.rows(connection, "SELECT name, section, flags, arrival, arrival_time, departure, departure_time, present FROM dogs WHERE id = :id", id=dog_id)[0]
        return {"dog_id": dog_id, "name": info["name"], "zone": info["section"] or None, "flags": board.flag_list(info["flags"]), "arrived": str(info["arrival"]) if info["arrival"] else None, "arrives_at": board.clock(info["arrival_time"]), "goes_home": str(info["departure"]) if info["departure"] else None, "goes_home_at": board.clock(info["departure_time"]), "checked_in": bool(info["present"])}
    return await on_board(work)


@mcp.tool(annotations=writes("Add a dog", destructive=False))
async def add_dog(name: str, zone: str = "", arrived: str = "", arrives_at: str = "", goes_home: str = "", goes_home_at: str = "", always_remember: str = "") -> dict:
    """Add a new dog with its spot on the board, its arrival and go-home dates (YYYY-MM-DD) and times (like 7:15 AM). It counts as checked in unless it arrives on a later day; it shows on the board from its arrival round. Check list_dogs first so you don't add a dog that is already there. Then use set_feeding_sheet for what it eats."""
    def work(connection):
        dog_id = board.add_dog(connection, name, zone=zone, arrival=arrived, departure=goes_home, feed_note=always_remember, arrival_time=arrives_at, departure_time=goes_home_at, today=board.local_now(LOCAL_TZ).date(), by=acting.get()["by"])
        return {"dog_id": dog_id, "name": name.strip(), "zone": zone.strip() or None}
    return await on_board(work)


@mcp.tool(annotations=read_only("Arrivals and departures"))
async def get_in_out(days: int = 0) -> dict:
    """Who arrives and who goes home, day by day from today, in order of time (dogs with no time last that day). days defaults to IN_OUT_DAYS (7)."""
    return {"days": await on_board(lambda connection: board.movements(connection, board.local_now(LOCAL_TZ).date(), days or board.MOVES_DAYS))}


@mcp.tool(annotations=writes("Mark arrived or gone home", destructive=False))
async def mark_in_out(dog: str, kind: str, done: bool = True) -> dict:
    """Mark in In & out that a dog arrived (kind arrives) or went home (kind leaves), as the crew says it. It takes the time now. Going home takes the dog off the feeding board and keeps its record; arriving puts it on. done false takes the mark off (not here yet, or still here)."""
    def work(connection):
        dog_id = board.find_dog(connection, dog)
        board.mark_move(connection, dog_id, kind, done, by=acting.get()["by"])
        info = board.rows(connection, "SELECT name, present, arrived_at, left_at FROM dogs WHERE id = :id", id=dog_id)[0]
        return {"dog_id": dog_id, "name": info["name"], "checked_in": bool(info["present"]), "arrived_at": info["arrived_at"].isoformat(timespec="minutes") if info["arrived_at"] else None, "went_home_at": info["left_at"].isoformat(timespec="minutes") if info["left_at"] else None}
    return await on_board(work)


@mcp.tool(annotations=writes("Add an In & out note", destructive=False))
async def add_in_out_note(dog: str, note: str, kind: str = "any") -> dict:
    """Leave a note on a dog's arrival or departure in In & out, like "not friendly with other dogs: try #3, if that fails Husky Yard" or "owner brings his own food". kind is arrives, leaves or any (shows on both)."""
    def work(connection):
        dog_id = board.find_dog(connection, dog)
        note_id = board.add_move_note(connection, dog_id, note, kind, acting.get()["by"])
        return {"note_id": note_id, "dog_id": dog_id}
    return await on_board(work)


@mcp.tool(annotations=read_only("List board changes"))
async def list_board_changes(person: str = "", hours: int = 0, include_routine: bool = False) -> dict:
    """Changes made on the boards (feeding cards and sheets, Kanban tasks, In & out, spots), newest first, from the last hours (default CHANGES_HOURS, 24): who made it, what changed, when, the dog or task, and who has reviewed it. With person, only what that person hasn't reviewed yet and didn't make themselves, which is what shows outlined in blue in their view. include_routine adds the everyday ticks (Ready, Fed, portions moved, tasks moved between columns, shift check-ins)."""
    def work(connection):
        found = board.changes(connection, person, hours or None, include_routine, unseen_only=bool(person))
        return {"person": person or None, "count": len(found), "changes": found}
    return await on_board(work)


@mcp.tool(annotations=writes("Mark board changes reviewed"))
async def mark_changes_reviewed(person: str, change_ids: list[int] | None = None) -> dict:
    """Mark changes as reviewed for one person (a volunteer's name, or Owner for whoever signs in with the admin password), so the blue outline goes away in that person's view only. Without change_ids it marks everything that person still has to review. Do it only when that person says they've seen the changes."""
    def work(connection):
        marked = board.mark_seen(connection, person, change_ids)
        return {"marked": marked, "still_to_review": len(board.changes(connection, person))}
    return await on_board(work)


@mcp.tool(annotations=read_only("Get volunteer shifts"))
async def get_shifts(days: int = 0) -> dict:
    """Volunteer shifts day by day from today (names and times from the SHIFTS setting), who signed up, who checked in or out and when, the open Kanban tasks assigned to each person, and on_shift_now: who is checked in to the shift happening now."""
    def work(connection):
        now = board.local_now(LOCAL_TZ)
        return {"days": board.shifts(connection, now.date(), days or board.MOVES_DAYS, now), "on_shift_now": board.on_shift(connection, now)}
    return await on_board(work)


@mcp.tool(annotations=writes("Change a volunteer's shift"))
async def set_shift(person: str, shift: str, action: str = "join", day: str = "") -> dict:
    """Put a volunteer on a shift (action join), check them in (in) or out (out), or take them off (leave). A name that isn't a user yet adds them, with no PIN. shift is a shift name like Morning or Afternoon; day is YYYY-MM-DD, today or tomorrow (default today). Returns that day's shifts."""
    def work(connection):
        chosen = board.as_day(day, LOCAL_TZ) if day else board.local_now(LOCAL_TZ).date()
        if acting.get()["role"] not in ("admin", "owner") and person.strip().lower() != acting.get()["name"].lower():
            raise ValueError("Volunteers can only add or remove themselves on a shift.")
        if action == "join":
            board.join_shift(connection, chosen, shift, person, by=acting.get()["by"])
        else:
            board.mark_shift(connection, chosen, shift, person, action, by=acting.get()["by"])
        now = board.local_now(LOCAL_TZ)
        return {"day": chosen.isoformat(), "shifts": board.shifts(connection, chosen, 1, now)[0]["shifts"]}
    return await on_board(work)


@mcp.tool(annotations=writes("Set the board's spots"))
async def set_board_zones(names: list[str]) -> dict:
    """Put the board's spots in this order (adding any new ones). Spots left out keep their place after these."""
    def work(connection):
        if acting.get()["role"] not in ("admin", "owner"):
            raise ValueError("Only admins can change the board's spots.")
        return board.set_zones(connection, names, by=acting.get()["by"])
    return {"zones": await on_board(work)}


@mcp.tool(annotations=writes("Rename a spot"))
async def rename_board_zone(old: str, new: str) -> dict:
    """Rename a spot on the board; its dogs and tasks move with it."""
    def work(connection):
        if acting.get()["role"] not in ("admin", "owner"):
            raise ValueError("Only admins can rename spots.")
        board.rename_zone(connection, old, new, by=acting.get()["by"])
        return {"zones": board.zone_names(connection)}
    return await on_board(work)


@mcp.tool(annotations=read_only("List tasks"))
async def list_tasks() -> dict:
    """The crew's Kanban: todo, doing and done (done only from this round), each in priority order with rank, id, title, note, dog, spot, due date, color, repeat (am, pm or both) and carried (like From this morning when it wasn't finished in its round)."""
    return await on_board(lambda connection: board.tasks(connection))


@mcp.tool(annotations=writes("Add a task", destructive=False))
async def add_task(title: str, column: str = "todo", note: str = "", dog: str | None = None, zone: str = "", due: str = "", color: str = "", position: int | None = None, assignee: str = "", at: str = "", repeat: str = "") -> dict:
    """Add a task to the crew's Kanban. column is todo, doing or done; position is its priority in that column (1 = first, default last); at is the estimated time to do it (like 10:30 AM); zone is the spot it's in (like #3); note says why it matters or why it goes first; assignee is the volunteer's name (empty for anyone; a name that isn't a user yet adds them, with no PIN, so an admin sets one later on People); dog is an id or name; due is YYYY-MM-DD; color is blue, lavender, pink, orange, green or yellow; repeat is am (every morning round), pm (every evening round), both (every round) or empty, and a repeating task comes back to todo by itself when its round starts."""
    def work(connection):
        dog_id = board.find_dog(connection, dog) if dog else None
        task_id = board.add_task(connection, title, column, note, dog_id, zone, due, color, acting.get()["by"], position, assignee, at, repeat)
        return {"task_id": task_id, "tasks": board.tasks(connection)}
    return await on_board(work)


@mcp.tool(annotations=writes("Update a task"))
async def update_task(task_id: int, column: str | None = None, position: int | None = None, assignee: str | None = None, at: str | None = None, title: str | None = None, note: str | None = None, dog: str | None = None, zone: str | None = None, due: str | None = None, color: str | None = None, repeat: str | None = None) -> dict:
    """Move a task to another column (todo, doing or done) or to another priority (position 1 = first in its column), assign it to a volunteer by name (empty string for anyone; a new name adds that user with no PIN), set its estimated time (at, like 10:30 AM, empty to clear), or change its title, note, dog (empty string to clear), spot, due date (empty to clear), color or repeat (am, pm, both, or empty to stop repeating). Only what you pass changes."""
    def work(connection):
        dog_id = board.find_dog(connection, dog) if dog else None
        board.update_task(connection, task_id, title=title, column=column, note=note, dog_id=dog_id, clear_dog=dog == "", zone=zone, due=due, color=color, position=position, assignee=assignee, planned_at=at, by=acting.get()["by"], repeat=repeat)
        return board.tasks(connection)
    return await on_board(work)


@mcp.tool(annotations=writes("Delete a task", destructive=True))
async def delete_task(task_id: int) -> dict:
    """Delete a task for good. To finish one, move it to done with update_task instead."""
    def work(connection):
        board.delete_task(connection, task_id, by=acting.get()["by"])
        return board.tasks(connection)
    return await on_board(work)


app = mcp.streamable_http_app()
