# Happy Tails

Dog photos and profiles for Happy Tails. Each dog has a page with its photos and a button that opens WhatsApp or email with a private link to its gallery, ready to send to the owner.

## Stack

- **FastAPI** with Jinja templates, one `style.css` and one `app.js`.
- **Postgres** for dogs and photos (SQLite locally when there is no `DATABASE_URL`).
- **S3-compatible bucket** (Railway Storage Bucket) for photos: original, a 2048 px version and a 720 px thumbnail per photo, served with signed URLs.

## Pages

- `/login`: sign in with `ADMIN_PASSWORD`.
- `/`: all dogs grouped by section, with search, **Upload photos** and **Add a dog**.
- `/upload`: pick the dog, then choose photos from the phone. They upload one by one with progress.
- `/dogs/new`: quick add with just a name (photo, section and size optional).
- `/dogs/{id}`: profile with **Send on WhatsApp**, **Send by email**, **Copy photo link**, photos (tap to view, download, set as main photo or delete) and details.
- `/dogs/{id}/edit`: section, size, dates, owner contact and notes; remove the dog.
- `/p/{token}`: the owner's private gallery. No sign-in and no owner data on it.

## Photos from the camera

`tools/happy_tails_photos.py` groups a folder of photos by dog and uploads the named groups. See `tools/README.md` (in Spanish) for how to run it on Windows.

## Environment variables

| Variable | Use |
| --- | --- |
| `ADMIN_PASSWORD` | Password to sign in |
| `SECRET_KEY` | Signs the session cookie |
| `PUBLIC_URL` | Base address used in the links sent to owners |
| `DATABASE_URL` | Postgres connection |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_REGION`, `S3_URL_STYLE` | Photo bucket |
| `PHOTO_DATE_MAX_AGE_MONTHS` | If a photo's camera date is older than this many months before it was uploaded, or in the future, the upload date is used instead. Default 2 |
| `SEED_SAMPLES` | `true` adds the 8 sample dogs from `samples/` (drawn pictures, made-up owners) on start |

## Deploy on Railway

1. Service from this repo (uses `Dockerfile` and the `/health` check in `railway.json`).
2. Postgres, with `DATABASE_URL=${{Postgres.DATABASE_URL}}`.
3. Storage Bucket, with its credentials in the `S3_*` variables.
4. `ADMIN_PASSWORD`, `SECRET_KEY` and `PUBLIC_URL`.

## Local

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --env-file .env
```
