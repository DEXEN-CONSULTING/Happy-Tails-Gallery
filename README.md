# Happy Tails

Dog photos and profiles for Happy Tails. Each dog has a page with its photos and a button that opens WhatsApp or email with a private link to its gallery, ready to send to the owner.

## Stack

- **FastAPI** with Jinja templates, one `style.css` and one `app.js`.
- **Postgres** for dogs and photos (SQLite locally when there is no `DATABASE_URL`).
- **S3-compatible bucket** (Railway Storage Bucket) for photos: original, a 2048 px version and a 720 px thumbnail per photo, served with signed URLs.

## Pages

- `/login`: sign in with `ADMIN_PASSWORD`.
- `/`: **Feeding**, the main screen. It copies the steel board by the kitchen: each spot (Holiday Room, #2, #3, #5, #5-1, Husky Yard…) with its kennel cards, their paper flags and a slip with what the dog eats this round. It works in rounds by the clock (`TIME_ZONE`): the morning round starts at 5 AM and the evening round at 1 PM (both set by environment variables, below), each with every dog that eats in it back to To feed, and shows only the dogs that eat in that round. Each card is To feed, Ready to carry or Fed. Blue flags show by themselves on the day a dog goes home. When a dog served from the FR is fed, the board asks to move one portion from F6 to FR. The page refreshes by itself when Claude or the crew change something, and when the next round starts.
- **Quick change** (button on the board, crew only): say or type one sentence, like "Clay went home", "Everyone in #2 ate" or "They pick up Clay at 4". It shows each change before and after, asks which dog when a name fits two, and saves only on a tap, with the name of whoever is signed in. `app/assistant.py` reads the sentence with Claude and makes the changes with the same `board_core` functions as the buttons. The board (dogs, feeding sheets, notes, tasks) goes to Anthropic with each sentence; owners' details don't.
- `/?tab=moves`: **In & out**: who arrives and who goes home, day by day, in order of time, with where each arriving dog goes, where each leaving dog is, and notes anyone can leave.
- Every change on the boards (a card's spot, tags, dates or sheet, a round note, Kanban tasks added, edited, reprioritized or deleted, In & out notes, spots) goes through one log, `board_core.record_change`, with who made it. Each person sees what others changed in the last `CHANGES_HOURS` outlined in blue, with "Lisa changed this: …" on hover, until they mark it reviewed; reviewing only clears it for that person. Everyday ticks (Ready, Fed, portions moved, tasks moved between columns, shift check-ins) are logged too but not outlined. Functions in `board_core.CHANGE_LISTENERS` get every change, ready for notifications. Admins can also step back through the last `HISTORY_ROUNDS` feeding rounds, with the Kanban tasks done in each.
- `/display` (admins): **Live screen** for a phone, tablet or TV that nobody touches. No buttons: it shows dogs here, the feeding round by spot, who comes and goes, what the crew is doing, who is on shift and the latest changes, and checks the server every `DISPLAY_REFRESH_SECONDS` (default 30), flipping the cards that changed. It reloads itself every `DISPLAY_RELOAD_HOURS` (default 6), at each new round and after a deploy, and keeps the screen awake where the browser allows it.
- `/?tab=shifts`: **Shifts**: each day's volunteer shifts; volunteers add themselves, check in and check out, and see the Kanban tasks with their name. Who is checked in now is ready for future notifications.
- `/?tab=tasks`: **Kanban** of responsibilities (walk a dog, feed one after its pill…): To do, Doing and Done, each in priority order, number 1 first. Drag a task by its handle to another column or up and down. It turns over with the feeding rounds: Done only shows the current round, a task set to repeat every morning, every evening or every round comes back to To do by itself when its round starts, and a task not finished in its round carries a tag like From this morning or From yesterday.
- `/dogs/{id}/feeding`: the dog's feeding sheet: one line per thing per meal, with the amount for that meal (never "x2"), where it's kept (FR, F1 to F6), medicine, and anything still to confirm, plus its spot, flags, go-home date and what to always remember.
- `/dogs`: all dogs grouped by section, with search, **Upload photos** and **Add a dog**.
- `/upload`: pick the dog, then choose photos from the phone. They upload one by one with progress.
- `/dogs/new`: quick add with just a name (photo, section and size optional).
- `/dogs/{id}`: profile with **Send on WhatsApp**, **Send by email**, **Copy photo link**, photos (tap to view, download, set as main photo or delete) and details.
- `/dogs/{id}/edit`: section, size, dates, owner contact and notes; remove the dog.
- `/p/{token}`: the owner's private gallery. No sign-in and no owner data on it.

## Board through Claude

`GET /board/changes` (signed in) returns one short fingerprint per area (`feeding`, `tasks`, `in_out`, `shifts`, `pending`, the last for the changes you still have to review) plus the current round, so a screen can poll it every 30 to 60 seconds and redraw only what changed. `GET /board/pending` lists the changes the signed-in person hasn't reviewed (who, what, when, `target` dog or task and `target_id`), and `POST /board/pending/seen` with `id` fields (or JSON `{"ids": [...]}`, or nothing for all) marks them reviewed for that person.

- `/rounds` (crew): **Sort by round**. Photos taken with less than `ROUND_GAP_SECONDS` (default 60) between them make a round. A person says which dogs went out, taps one photo of each when there are several, and the app splits the round among those dogs only. Nothing is saved until the person checks the piles and presses Save; photos that aren't clear (the two best dogs less than `ROUND_MARGIN` apart, or a dog outside the round that looks much closer) stay waiting. Works best with up to `ROUND_DOGS` (default 4) dogs. Each saved round can be undone right away or from History. A pause can cut one round in pieces. Two pieces up to `ROUND_JOIN_MINUTES` (default 10) apart join by themselves when both already have exactly the same dogs; a dog counts when a person confirmed it in one photo or the app named it in `ROUND_NAMED_MIN` (default 2). Bits in between without names and under `ROUND_LOOSE_PHOTOS` (default 10) photos go along with them. When it isn't clear (no names yet, or only some dogs in common) the page asks, and Join them puts them together in one tap and No stops the question; pieces with different dogs are not asked about. Split it takes any joined round apart and it stays apart. Joining changes no photo and no tag: only the choices are kept, in the `round_joins` setting.

The MCP server (`mcp/`) reads and writes the board with the same code as the app, `mcp/board_core.py` (the app's Dockerfile copies it in). Tools: `get_board`, `set_feeding_status`, `mark_restocked`, `get_feeding_sheet`, `set_feeding_sheet`, `update_board_card`, `add_dog`, `set_board_zones`, `rename_board_zone`, `list_tasks`, `add_task`, `update_task`, `delete_task`.

To make designs, `get_photo` sends a 720 px preview by default. With `size` (up to 2048 px) or `crop` (one part of the photo, as fractions of its width and height) it sends the original's pixels, for AIs that can't open the signed links.

Each person connects their own AI: in Claude (or any app that takes a custom MCP connector) they add the server's `/mcp` address and sign in on its page with the name and PIN they use in the app, or admins with their email and password. The connection is theirs: changes are saved as "Ana via Claude", volunteers can only put themselves on shifts and only admins change the spots, and it stops working when an admin makes them inactive. Wrong tries count toward the same 5 tries and 5 minute wait as the app. Leaving the name empty and typing `MCP_PASSWORD` (or `ADMIN_PASSWORD`) still connects as before, saved as "Claude".

| Table | Columns |
| --- | --- |
| `feed_items` | `dog_id`, `meal` (am, pm), `kind` (food, medicine, extra), `spot`, `amount` (for that meal), `what`, `note`, `unsure`, `position` |
| `sections` | `name`, `position`: the spots, in board order, for the gallery and the board alike. `board_zones` and `dogs.board_zone` are no longer used |
| `board_cards` | `day`, `meal`, `dog_id`, `status` (pending, ready, fed), `note`, `restocked`, `updated_by`, `updated_at` |
| `board_tasks` | `title`, `note`, `column` (todo, doing, done), `color`, `dog_id`, `zone`, `due`, `position`, `created_by`, `repeat` (am, pm, both), `round_day` and `round_meal` (the round it belongs to) |
| `board_task_done` | one row each time a task moves to Done, for the round history |
| `board_changes` | `at`, `by_name`, `area` (feeding, tasks, in_out, shifts), `what`, `target` (dog, task, zone, shift), `target_id`, `dog_id`, `routine` |
| `people` | a name typed in Who does it or a shift that isn't a user yet adds one with no PIN (`pin_hash` empty); they can't sign in and don't show on the sign-in page until an admin sets a PIN on People |
| `board_change_seen` | `change_id`, `viewer`, `seen_at`: who reviewed each change |
| `dogs` | `section` is the dog's spot, shared by the gallery and the board (the `sections` table is the one list of spots); adds `flags`, `feed_note`, `eats_last` |

`app/board_seed.py` filled the first board once, from the kennel cards of Dec 22, 2026.

## Photos from the camera

`tools/happy_tails_photos.py` groups a folder of photos by dog and uploads the named groups. See `tools/README.md` (in Spanish) for how to run it on Windows.

## Desktop apps

`/sync` (Computer sync) has the downloads and adds a computer. The apps are in `windows/` and `macos/`.

- **Windows**: upload only. Put in the camera card and the photos go straight from the card to Happy Tails. Nothing is copied to the PC.
- **Mac**: keeps a copy of every photo, all together in the folder chosen on that Mac (Keep everything, which never removes anything, or Match the app), or **Only upload**, which downloads and copies nothing.

In upload only mode the card is emptied only when every photo is confirmed by Happy Tails. If one is missing or damaged nothing is erased, and trying again continues where it left off. Videos and other files are never uploaded or erased.

## Find me in photos

Each crew member can turn this on in My profile, for themselves only, after a short notice; it is off by default and admins can't turn it on for anyone. They add 1 to 3 photos of their face. The recognizer (OpenCV's YuNet face finder and SFace) makes a face fingerprint from those photos and looks for it in uploads where it saw people. Faces that don't match anyone who turned it on are not kept in any form. Matches show in My profile and on the crew page (`/crew`), where Not me hides a wrong one. Turning it off, or an admin making the person inactive, deletes the example photos, the fingerprints and the list of matches.

## Environment variables

| Variable | Use |
| --- | --- |
| `ADMIN_PASSWORD` | Password to sign in |
| `SECRET_KEY` | Signs the session cookie |
| `PUBLIC_URL` | Base address used in the links sent to owners |
| `DATABASE_URL` | Postgres connection |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_REGION`, `S3_URL_STYLE` | Photo bucket |
| `PHOTO_DATE_MAX_AGE_MONTHS` | If a photo's camera date is older than this many months before it was uploaded, or in the future, the upload date is used instead. Default 2 |
| `INVITE_DAYS` | How many days an invitation link works. Default 7 |
| `SWIPE_BAND` | How far below the automatic match level a photo still goes to the swipe queue with its two most likely dogs. Set it on both the app and the recognizer. Default 0.12 |
| `STAY_FILTER`, `STAY_MARGIN_DAYS` | Sorting by stay: a photo is only matched to dogs that were here on its date, give or take `STAY_MARGIN_DAYS` (default 1), and the dogs suggested in Unnamed and the swipe are only those too; every other dog is still in the Another dog list. `STAY_FILTER=off` compares with every dog. Photos uploaded as old are always compared with every dog. Set both on the app and the recognizer |
| `REFERENCE_MIN` | How many confirmed photos a dog needs before the recognizer names it on its own (default 4). In Unnamed, dogs that were here that day and have fewer are listed under Also here that day. Set it on both the app and the recognizer |
| `PEOPLE_MODE` | Recognizer: what to do with people in a dog's photo before taking its fingerprint: `none` (default), `gray`, `blur` or `tight`. Tested on Dec 20 with 136 confirmed examples in photos with people: none got 126 right, the other three 124. Changing it redoes those fingerprints |
| `PERSON_CONFIDENCE`, `PEOPLE_BATCH` | Recognizer: how sure it must be that a shape is a person before it blanks that person out of a dog's fingerprint (default 0.35), and how many older photos it checks for people per pass (default 300). It finds people only, never who they are, and stores just how many it saw (`people` on uploads and dog photos) |
| `FACE_MATCH`, `FACE_SCORE` | Recognizer, Find me in photos: how close a face must be to someone's own example photos to count as them (default 0.42), and how sure it must be that something is a face (default 0.8) |
| `SMALL_DOG`, `MAIN_DOG_FOCUS` | Recognizer, main dog check: a dog smaller than `SMALL_DOG` of the photo (default 0.1) and less sharp than `MAIN_DOG_FOCUS` times the sharpest part of the photo (default 0.35) is a background dog: it is set aside and never asked about, even when it's the only dog the detector found. `TINY_DOG`, `EDGE_DOG` and `SECOND_DOG` still set aside tiny dogs, cut-off dogs and dogs much less prominent than the main one |
| `LIKE_PRIORITY_ROLES` | Likes: every signed-in person (volunteers, admins, the owner) can like a photo with the heart in the photo viewer, see who liked it ("Liked by …", in the viewer menu) and find their own likes in **My likes** (`/likes`). A like from someone with one of these roles (default `owner,admin`; the ADMIN_PASSWORD login counts as owner) marks the photo as preferred: `liked` on uploads and dog photos, `preferred` in `/api/best-photos`, `GET /api/liked-photos` (same `STUDIO_TOKEN`; preferred first, with `liked_by`) and `preferred` in the MCP's `list_photos` (filter with `preferred=true`). Likes made before per-person likes count as preferred under the name "Earlier likes" until an owner or admin removes the like |
| `CLAUDE_SHARE_PEOPLE` | Share with Claude: names, separated by commas, of the people on the People page who see the share button in the photo viewer and in the selection bar. It sends the photos' refs (`p123`, `o45`), the dogs' names and, for up to 10 photos, a small copy of each one with its ref written under it, to the app picked in the phone's share menu; on a computer it copies the refs. Empty (default) turns it off for everyone |
| `MANY_DOGS` | Recognizer and app: a photo with this many main dogs or more (default 2) is never sorted to a dog or asked about; it stays in All photos (and Group photos). Dogs the main dog check sets aside as background don't count, so a photo with one main dog and others far behind it is still sorted to the main dog. Set it on both the app and the recognizer. On Dec 23 the photos with more than one main dog that were already in dogs' photos were taken out once (albums, covers, liked and public photos stay); it is in the change log and can be undone there |
| People with dogs | A photo with a person in it (`people` > 0) is never sorted to a dog: it stays with the people's photos (Other photos and each person's photos) and its dogs are never asked about. Photos already in a dog's photos are taken out of them too, except ones in an album, set as a cover, liked or public; each pass is in the change log and can be undone there |
| `BLUR_MAX`, `DUPLICATE_MATCH`, `DUPLICATE_MINUTES`, `TIDY_BATCH`, `TIDY_ARCHIVE` | Recognizer, photo tidy-up: a photo whose sharpness (variance of the Laplacian on the dog, or the whole photo) is under `BLUR_MAX` is archived as out of focus; photos taken within `DUPLICATE_MINUTES` of each other whose whole-photo fingerprints match at `DUPLICATE_MATCH` or more are look-alikes, and all but the sharpest are archived. Photos in albums, covers and photos someone restored or archived by hand are never archived by it. `TIDY_ARCHIVE=off` only measures and logs. Nothing is deleted |
| `BACKGROUND_MATCH` | Recognizer, Backgrounds (`/backgrounds`): a photo with no dog and no person whose CLIP fingerprint (already computed, no paid model) scores this or more as a landscape or a place (trees, snow, sky, a fence, the houses) goes to Backgrounds instead of the archive. Default 0.5. `SCENE_WEIGHTS` in `recognizer/main.py` was fitted on Dec 30 with 300 photos labelled by eye; tested on photos it had not seen, 106 of the 119 it picked were right and it missed 9 of 115. Look-alike shots from the same burst are archived like any other, keeping the sharpest. `uploads.background` is true, false or null (not looked at yet); `background_by` has the person who added it or took it out, and the recognizer never changes those. To look at every photo again after changing the scenes or the limit, raise `BACKGROUND_VERSION`. Other tools read them with `GET /api/backgrounds` (same keys as `/api/best-photos`; `limit`, `offset`, `orientation`) or the MCP's `list_other_photos` with `backgrounds=true` |
| `CONFLICT_GAP` | How much more a photo must look like the other dog before a swipe answer is held for an admin to check. Default 0.08 |
| `ANTHROPIC_API_KEY` | Turns on Quick change, the helper on the board. Without it the button doesn't show |
| `ASSISTANT_DAILY_MAX`, `ASSISTANT_PERSON_MAX` | How many sentences the helper reads a day, for everyone and for each person. Default `200` and `80` |
| `ASSISTANT_MODEL` | Claude model the helper uses. Default `claude-haiku-5-5` |
| `TIME_ZONE` | Happy Tails' clock for the board, rounds and In & out, on the app and the MCP server. Default `America/Toronto` |
| `FEEDING_MORNING_START`, `FEEDING_EVENING_START` | When the morning and evening feeding rounds start and the board starts over, like `5:00` and `13:00` (defaults). Before the morning start the board still shows the night before's evening round. Set them on the app and the MCP server |
| `FEEDING_MORNING_IF_ARRIVING_BEFORE`, `FEEDING_EVENING_IF_LEAVING_FROM` | On an arrival day the dog shows in the morning round only if it arrives before this time (default `13:00`); on a go-home day it shows in the evening round only if it leaves at or after this time (default `17:00`). Dogs with no time show in both |
| `IN_OUT_DAYS` | How many days In & out and Shifts list, from today. Default 7 |
| `KANBAN_DONE_ROUNDS` | How many feeding rounds the Kanban's Done column shows, counting the current one. Default 1: Done starts empty at each round, and what was finished stays in the admin's round history |
| `KANBAN_LATE_TAGS` | `off` stops tagging unfinished tasks with the round they come from (From this morning, From yesterday…). Default on |
| `CHANGES_HOURS` | How far back changes stay outlined for review on the boards. Default 24 |
| `HISTORY_ROUNDS` | How many past feeding rounds admins can look back at (read only). Older rounds are deleted. Default 5 |
| `SHIFTS` | The volunteer shifts each day, as `Name start-end` separated by commas. Default `Morning 7:00-12:00, Afternoon 13:00-18:00`. Set it on the app and the MCP server |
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

## Albums

Anyone signed in can make an album: a name, a description and any photos, of dogs or not. Each album has a link at `/a/<share_token>` that shows only that album, with no sign-in, and lets people download each photo. Only the person who made it, or an admin, can change it.

| Table | Columns |
| --- | --- |
| `albums` | `id`, `name`, `description`, `share_token`, `created_by` (the person's name), `created_at` |
| `album_items` | `id`, `album_id`, `upload_id` or `photo_id`, `position`, `added_by`, `created_at` |

An item points at `uploads` when the photo came in through an upload (sorted or not, including Other photos), and at `dog_photos` only for photos added straight to a dog's profile. Read the image keys from whichever one is set. Items are shown by `position`, then `id`.

## Guests and invitations

On People, admins can turn on a guest link. Guests can look at the dogs, their photos, Other photos and the albums, but can't change anything, and they don't see owners' contact details or notes. A new guest link makes the old one stop working; turning it off signs every guest out. The name guests are told to ask for an invitation is set on the same card.

Invitation links work once and expire after `INVITE_DAYS`. Whoever opens one writes their name and a 4-digit PIN and joins as a volunteer or staff.
