"""Daily approval email for Lisa: the Content Studio posts waiting for her OK,
with Approve and Reject buttons that work without signing in.

The posts live in Content Studio (InstaGod). This app reads them and approves
or rejects them through its token API, builds the email, and sends it with
Resend once a day at BRIEF_HOUR (Happy Tails time).

Variables on the happy-tails service:
  RESEND_API_KEY     Resend key (required to send)
  BRIEF_TO           recipients, comma separated
  BRIEF_FROM         verified sender, e.g. Happy Tails <content@mail.dexen.dev>
  BRIEF_REPLY_TO     where replies go (Resend only sends)
  BRIEF_HOUR         HH:MM local, default 08:00
  BRIEF_NAME         name for the greeting
  BRIEF_LINK_HOURS   how long the buttons work, default 72
  STUDIO_API_URL     Content Studio API, e.g. http://content-studio-api.railway.internal:8100
  STUDIO_API_TOKEN   same value as BRIEF_TOKEN on content-studio-api
  STUDIO_BRAND       brand slug in Content Studio, default happy-tails

Nothing is sent when no post is waiting. The last send is kept in
app_settings (brief_last), so a deploy never repeats the day's email.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Query
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.db import AppSetting, SessionLocal

LOCAL_TZ = ZoneInfo(os.getenv("TIME_ZONE", "America/Toronto"))
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")
CATCHUP = timedelta(hours=3)
CAPTION_CHARS = 480
HEADERS = {"X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
           "Content-Security-Policy": "default-src 'none'; img-src https:; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def signer():
    return URLSafeTimedSerializer(env("SECRET_KEY") or env("STUDIO_API_TOKEN"), salt="brief-action")


def link_hours():
    return int(env("BRIEF_LINK_HOURS", "72"))


def action_link(post_id: int, action: str):
    return f"{PUBLIC_URL}/brief/action?t={signer().dumps({'q': post_id, 'a': action})}"


def read_token(token: str):
    data = signer().loads(token, max_age=link_hours() * 3600)
    if data.get("a") not in ("approve", "reject") or not isinstance(data.get("q"), int):
        raise BadSignature("bad action")
    return data


def studio(method: str, path: str, body: dict | None = None):
    request = urllib.request.Request(f"{env('STUDIO_API_URL').rstrip('/')}/brief/{env('STUDIO_BRAND', 'happy-tails')}{path}",
                                     method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {env('STUDIO_API_TOKEN')}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, {}


def is_video(url: str):
    return url.lower().split("?")[0].endswith((".mp4", ".mov", ".webm"))


def sized(url: str, transform: str):
    if "res.cloudinary.com" in url and "/upload/" in url and not is_video(url):
        return url.replace("/upload/", f"/upload/{transform}/", 1)
    return url


def when(iso: str | None):
    if not iso:
        return None
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return None
    moment = moment.replace(tzinfo=LOCAL_TZ) if moment.tzinfo is None else moment.astimezone(LOCAL_TZ)
    return moment.strftime("%a, %b %-d at %-I:%M %p")


def kind(post: dict):
    images = post.get("imagenes") or []
    platform = (post.get("plataforma") or "instagram").capitalize()
    if (post.get("formato") or "").lower() in ("historia", "story", "aviso") or post.get("tipo") == "story":
        shape = "Story"
    elif images and is_video(images[0]):
        shape = "Reel"
    elif len(images) > 1:
        shape = f"Carousel, {len(images)} slides"
    else:
        shape = "Post"
    return f"{platform} · {shape}"


def card(post: dict):
    images = post.get("imagenes") or []
    caption = (post.get("caption") or "").strip()
    short = caption if len(caption) <= CAPTION_CHARS else caption[:CAPTION_CHARS].rsplit(" ", 1)[0] + "…"
    goes_live = when(post.get("scheduled_datetime"))
    return {"kind": kind(post), "when": f"Goes live {goes_live}" if goes_live else "Goes live at the next open time after you approve",
            "video": images[0] if images and is_video(images[0]) else "",
            "image": sized(images[0], "w_1072,c_limit,f_jpg,q_auto") if images and not is_video(images[0]) else "",
            "thumbs": [sized(url, "w_200,h_200,c_fill,f_jpg,q_auto") for url in images[1:6]], "more": max(len(images) - 6, 0),
            "caption": short, "approve": action_link(post["id"], "approve"), "reject": action_link(post["id"], "reject")}


def build(today: datetime | None = None):
    status, data = studio("GET", "/pendientes")
    if status != 200:
        raise RuntimeError(f"Content Studio answered {status}")
    posts = data.get("piezas") or []
    if not posts:
        return None
    today = today or datetime.now(LOCAL_TZ)
    count = len(posts)
    hours = link_hours()
    context = {"name": env("BRIEF_NAME"), "date": today.strftime("%A, %B %-d"), "count": count,
               "waiting": "1 post is" if count == 1 else f"{count} posts are", "cards": [card(post) for post in posts],
               "review_url": data.get("marca", {}).get("review_url", ""),
               "lasts": f"{hours // 24} days" if hours % 24 == 0 and hours >= 48 else f"{hours} hours"}
    subject = f"{'1 post' if count == 1 else f'{count} posts'} waiting for your approval, {today:%b} {today.day}"
    html = templates.get_template("brief_email.html").render(subject=subject, **context)
    lines = [f"Good morning{', ' + context['name'] if context['name'] else ''}", "",
             f"{context['waiting']} waiting for your OK. Nothing goes live until you approve it.", ""]
    for item in context["cards"]:
        lines += [item["kind"], item["when"], item["caption"], f"Approve: {item['approve']}", f"Reject: {item['reject']}", ""]
    lines.append(f"Review page: {context['review_url']}")
    return subject, html, "\n".join(lines), count


def recipients():
    return [address.strip() for address in env("BRIEF_TO").split(",") if "@" in address]


def send(to: list[str]):
    built = build()
    if built is None:
        print("brief: nothing waiting, no email", flush=True)
        return 0
    subject, html, plain, count = built
    if not env("RESEND_API_KEY"):
        raise RuntimeError("RESEND_API_KEY is missing")
    payload = {"from": env("BRIEF_FROM"), "to": to, "subject": subject, "html": html, "text": plain}
    if env("BRIEF_REPLY_TO"):
        payload["reply_to"] = env("BRIEF_REPLY_TO")
    request = urllib.request.Request("https://api.resend.com/emails", method="POST", data=json.dumps(payload).encode(),
                                     headers={"Authorization": f"Bearer {env('RESEND_API_KEY')}", "Content-Type": "application/json", "User-Agent": "happy-tails-brief"})
    try:
        with urllib.request.urlopen(request, timeout=30):
            pass
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Resend answered {error.code}: {error.read()[:300]!r}") from None
    print(f"brief: sent {count} post(s) to {len(to)} recipient(s)", flush=True)
    return count


def due(now: datetime, hour: str, last: str, key: str):
    hh, mm = (int(part) for part in hour.split(":", 1))
    planned = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return last != key and planned <= now < planned + CATCHUP


def tick(now: datetime | None = None):
    to = recipients()
    if not to:
        return False
    now = now or datetime.now(LOCAL_TZ)
    key = f"{now.date().isoformat()}|{','.join(sorted(to))}"
    with SessionLocal() as db:
        row = db.get(AppSetting, "brief_last") or AppSetting(name="brief_last", value="")
        if not due(now, env("BRIEF_HOUR", "08:00"), row.value, key):
            return False
        row.value = key
        db.merge(row)
        db.commit()
    send(to)
    return True


def loop():
    while True:
        try:
            tick()
        except Exception as error:
            print(f"brief: failed {type(error).__name__}: {str(error)[:300]}", flush=True)
        time.sleep(30)


def start():
    if env("STUDIO_API_URL") and env("STUDIO_API_TOKEN"):
        print(f"brief: daily at {env('BRIEF_HOUR', '08:00')} to {len(recipients())} recipient(s)", flush=True)
        threading.Thread(target=loop, daemon=True).start()


def page(title: str, body: str = "", post: dict | None = None, form: dict | None = None, status: int = 200):
    html = templates.get_template("brief_page.html").render(title=title, body=body, post=post, form=form,
                                                             review_url=f"{env('STUDIO_REVIEW_URL') or 'https://cs.happytails.dexen.dev/review/' + env('STUDIO_BRAND', 'happy-tails')}")
    return HTMLResponse(html, status_code=status, headers=HEADERS)


def resolve(token: str):
    try:
        data = read_token(token)
    except SignatureExpired:
        return None, None, page("This link has expired", "Please use the review page to approve or reject this post.", status=410)
    except BadSignature:
        return None, None, page("This link isn't valid", "Please use the review page instead.", status=400)
    code, post = studio("GET", f"/queue/{data['q']}")
    if code == 404:
        return None, None, page("This post is no longer here", "It may have been removed from the plan.", status=404)
    if code != 200:
        return None, None, page("We couldn't reach Content Studio", "Please try again in a minute, or use the review page.", status=502)
    if post.get("estado") != "pendiente":
        done = {"programado": "It's already approved" + (f" and goes live {when(post.get('scheduled_datetime'))}." if post.get("scheduled_datetime") else "."),
                "publicado": "It's already live.", "rechazado": "It was already rejected.", "descartado": "It was already rejected or removed."}
        return None, None, page("Already decided", done.get(post.get("estado"), "Nothing is waiting on this post right now."))
    return data, post, None


@router.get("/brief/action")
def confirm(t: str = Query(..., max_length=600)):
    data, post, error = resolve(t)
    if error:
        return error
    approve = data["a"] == "approve"
    return page("Approve this post?" if approve else "Reject this post?", post=card(post), form={"token": t, "approve": approve})


@router.post("/brief/action")
def decide(t: str = Form(..., max_length=600), note: str = Form("", max_length=400)):
    data, post, error = resolve(t)
    if error:
        return error
    if data["a"] == "approve":
        code, answer = studio("POST", f"/queue/{post['id']}/aprobar")
        if code != 200:
            return page("We couldn't approve it", "Please try again from the review page.", status=502)
        print(f"brief: post {post['id']} approved from the email", flush=True)
        goes_live = when(answer.get("scheduled_datetime"))
        return page("Approved, thank you", f"It goes live {goes_live}." if goes_live else "It's scheduled.")
    code, _ = studio("POST", f"/queue/{post['id']}/rechazar", {"motivo": note.strip()[:200] or None})
    if code != 200:
        return page("We couldn't reject it", "Please try again from the review page.", status=502)
    print(f"brief: post {post['id']} rejected from the email", flush=True)
    return page("Rejected, thank you", "We won't post it. Your note helps us make the next one better.")


def preview():
    built = build()
    if built is None:
        return page("Nothing waiting", "There are no posts waiting for approval right now, so no email would go out.")
    return HTMLResponse(built[1], headers=HEADERS)

