"""The feeding board and the task board, shared by the app and the MCP server.

Both services import this one file (the app adds mcp/ to its path), so the board reads the same on the phone and through Claude.
Every function takes a SQLAlchemy connection and works in plain SQL on the app's tables."""

import hashlib
import json
import os
import re
import secrets
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text

MEALS = {"am": "Morning", "pm": "Evening"}
STATUSES = {"pending": "To feed", "ready": "Ready to carry", "fed": "Fed", "skipped": "Didn't eat"}
COLUMNS = {"todo": "To do", "doing": "Doing", "done": "Done"}
KINDS = {"food": "Food", "medicine": "Medicine", "extra": "Extra"}
FLAG_COLORS = ["blue", "lavender", "pink", "orange", "green", "yellow"]
HIDDEN_ZONES = ("Lisa's",)
FLAG_FIXED = {"blue": "Goes home today. The board adds it by itself.", "pink": "Medicine", "yellow": "Special food", "orange": "Pay attention, like not friendly or escapes", "lavender": "Moves to another spot", "green": "In a temporary spot"}
DAYCARE_ZONES = ("#DC", "Daycare")
NO_ZONE = "No spot yet"
LEAVING_FLAG = "blue"


def rows(conn, sql: str, **params):
    return [dict(row._mapping) for row in conn.execute(text(sql), params)]


def local_now(tz):
    return datetime.now(tz)


CONNECT = None


def current_round(tz, clock_only: bool = False):
    now = local_now(tz)
    clock = (now.date() - timedelta(days=1), "pm") if now.time() < MORNING_START else (now.date(), "am" if now.time() < EVENING_START else "pm")
    if clock_only or not CONNECT:
        return clock
    with CONNECT() as conn:
        found = rows(conn, "SELECT value FROM app_settings WHERE name = 'round_started_early'")
    if found and found[0]["value"]:
        day, meal = found[0]["value"].split("|")
        started = (date.fromisoformat(day), meal)
        if (started[0], started[1] == "pm") > (clock[0], clock[1] == "pm"):
            return started
    return clock


def order_zone(conn, dog_ids: list[int], zone: str, by: str):
    for position, dog_id in enumerate(dog_ids, start=1):
        conn.execute(text("UPDATE dogs SET board_order = :position WHERE id = :id"), {"position": position, "id": dog_id})
    record_change(conn, by, "feeding", f"Changed the order in {zone}", routine=True)


def finish_round(conn, tz, by: str, undo: bool = False):
    clock = current_round(tz, clock_only=True)
    if undo:
        conn.execute(text("DELETE FROM app_settings WHERE name = 'round_started_early'"))
        record_change(conn, by, "feeding", f"Went back to the {MEALS[clock[1]].lower()} round")
        return clock
    following = next_round(*clock)
    conn.execute(text("INSERT INTO app_settings (name, value) VALUES ('round_started_early', :value) ON CONFLICT (name) DO UPDATE SET value = excluded.value"), {"value": f"{following[0].isoformat()}|{following[1]}"})
    record_change(conn, by, "feeding", f"Finished the {MEALS[clock[1]].lower()} round early and started the {MEALS[following[1]].lower()} round")
    roll_tasks(conn, *following)
    return following


def previous_round(day: date, meal: str):
    return (day, "am") if meal == "pm" else (day - timedelta(days=1), "pm")


def next_round(day: date, meal: str):
    return (day, "pm") if meal == "am" else (day + timedelta(days=1), "am")


def recent_rounds(tz, back: int | None = None):
    found = [current_round(tz)]
    for _ in range(HISTORY_ROUNDS if back is None else back):
        found.append(previous_round(*found[-1]))
    return found


def prune_rounds(conn, tz):
    oldest_day, oldest_meal = recent_rounds(tz)[-1]
    conn.execute(text("DELETE FROM board_cards WHERE day < :day OR (day = :day AND meal = 'am' AND :meal = 'pm')"), {"day": oldest_day, "meal": oldest_meal})


def current_meal(tz):
    return current_round(tz)[1]


def resolve_round(day, meal, tz):
    if not day and not (meal or "").strip():
        return current_round(tz)
    return as_day(day, tz) if day else current_round(tz)[0], as_meal(meal, tz)


def as_day(value, tz):
    if isinstance(value, date):
        return value
    if not value or value == "today":
        return current_round(tz)[0]
    if value == "tomorrow":
        return local_now(tz).date() + timedelta(days=1)
    if value == "yesterday":
        return local_now(tz).date() - timedelta(days=1)
    return date.fromisoformat(str(value))


def as_meal(value, tz):
    value = (value or "").strip().lower()
    if value in ("am", "morning", "mañana", "manana"):
        return "am"
    if value in ("pm", "evening", "night", "tarde", "noche"):
        return "pm"
    return current_meal(tz)


def flag_list(value: str):
    return [flag for flag in (value or "").split(",") if flag in FLAG_COLORS]


def parse_time(value):
    if value is None or isinstance(value, time):
        return value
    text_value = str(value).strip().lower().replace(".", "")
    if not text_value:
        return None
    found = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text_value)
    if not found:
        raise ValueError(f"Can't read the time {value!r}. Use 7:15 AM or 17:45.")
    hour, minute, half = int(found.group(1)), int(found.group(2) or 0), found.group(3)
    if half == "pm" and hour < 12:
        hour += 12
    if half == "am" and hour == 12:
        hour = 0
    return time(hour, minute)


MORNING_START = parse_time(os.getenv("FEEDING_MORNING_START", "5:00"))
EVENING_START = parse_time(os.getenv("FEEDING_EVENING_START", "13:00"))
PM_LEAVE_FROM = parse_time(os.getenv("FEEDING_EVENING_IF_LEAVING_FROM", "17:00"))
AM_ARRIVE_BEFORE = parse_time(os.getenv("FEEDING_MORNING_IF_ARRIVING_BEFORE", "13:00"))
MOVES_DAYS = int(os.getenv("IN_OUT_DAYS", "7"))
HISTORY_ROUNDS = int(os.getenv("HISTORY_ROUNDS", "5"))
CHANGES_HOURS = int(os.getenv("CHANGES_HOURS", "24"))
TZ = ZoneInfo(os.getenv("TIME_ZONE", "America/Toronto"))
KANBAN_DONE_ROUNDS = max(1, int(os.getenv("KANBAN_DONE_ROUNDS", "1")))
KANBAN_LATE_TAGS = os.getenv("KANBAN_LATE_TAGS", "on").strip().lower() not in ("off", "false", "0", "no")
REPEATS = {"": "Doesn't repeat", "am": "Every morning", "pm": "Every evening", "both": "Every round"}
CHANGE_LISTENERS = []
DOG_FIELDS = {"section": "Spot", "flags": "Tags", "arrival": "Arrives", "arrival_time": "Arrives at", "arrival_spot": "Goes to on arrival", "departure": "Goes home", "departure_time": "Goes home at", "feed_note": "Always remember", "eats_last": "Eats last", "present": "Checked in"}
TASK_FIELDS = {"title": "Title", "note": "Note", "dog": "Dog", "zone": "Spot", "due": "Due", "color": "Color", "assignee": "Assigned to", "planned_at": "At"}


def clock(value):
    return value.strftime("%-I:%M %p") if value else None


def shown(value):
    if value is None or value == "":
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, time):
        return clock(value)
    if isinstance(value, date):
        return value.strftime("%b %-d")
    return str(value)


def record_change(conn, by: str, area: str, what: str, target: str = "", target_id: int | None = None, dog_id: int | None = None, routine: bool = False):
    change = {"at": datetime.now().astimezone(), "by": (by or "Someone")[:120], "area": area, "what": what, "target": target, "target_id": target_id, "dog_id": dog_id, "routine": routine}
    change["id"] = conn.execute(text("""INSERT INTO board_changes (at, by_name, area, what, target, target_id, dog_id, routine)
        VALUES (:at, :by, :area, :what, :target, :target_id, :dog_id, :routine) RETURNING id"""), change).scalar()
    for listener in CHANGE_LISTENERS:
        listener(conn, change)
    return change["id"]


def changes(conn, viewer: str = "", hours: int | None = None, routine: bool = False, unseen_only: bool = True):
    since = datetime.now().astimezone() - timedelta(hours=CHANGES_HOURS if hours is None else hours)
    found = rows(conn, """SELECT c.id, c.at, c.by_name, c.area, c.what, c.target, c.target_id, c.dog_id, d.name AS dog,
        coalesce((SELECT array_agg(s.viewer ORDER BY s.seen_at) FROM board_change_seen s WHERE s.change_id = c.id), '{}') AS seen_by
        FROM board_changes c LEFT JOIN dogs d ON d.id = c.dog_id
        WHERE c.at >= :since AND (:routine OR NOT c.routine)
        ORDER BY c.at DESC, c.id DESC""", since=since, routine=routine)
    viewer = viewer.strip().lower()
    listed = [{
        "id": row["id"], "at": row["at"].isoformat(timespec="minutes"), "by": row["by_name"], "area": row["area"], "what": row["what"],
        "target": row["target"], "target_id": row["target_id"], "dog_id": row["dog_id"], "dog": row["dog"], "seen_by": list(row["seen_by"]),
        "new_for_viewer": bool(viewer) and row["by_name"].lower() != viewer and viewer not in [name.lower() for name in row["seen_by"]],
    } for row in found]
    return [change for change in listed if change["new_for_viewer"]] if viewer and unseen_only else listed


def mark_seen(conn, viewer: str, ids: list[int] | None = None):
    viewer = viewer.strip()[:120]
    if not viewer:
        raise ValueError("Say who reviewed it")
    ids = [change["id"] for change in changes(conn, viewer)] if ids is None else ids
    for change_id in ids:
        conn.execute(text("INSERT INTO board_change_seen (change_id, viewer, seen_at) VALUES (:id, :viewer, :now) ON CONFLICT DO NOTHING"), {"id": change_id, "viewer": viewer, "now": datetime.now().astimezone()})
    return len(ids)


def in_round(dog: dict, day: date, meal: str):
    if dog["arrival"] and dog["arrival"] > day:
        return False
    if dog["departure"] and dog["departure"] < day:
        return False
    if dog["arrival"] == day and meal == "am" and dog["arrival_time"] and dog["arrival_time"] >= AM_ARRIVE_BEFORE:
        return False
    if dog["departure"] == day and meal == "pm" and dog["departure_time"] and dog["departure_time"] < PM_LEAVE_FROM:
        return False
    return bool(dog["present"]) or dog["arrival"] == day


def find_dog(conn, ref):
    if isinstance(ref, int) or str(ref).strip().isdigit():
        found = rows(conn, "SELECT id, name FROM dogs WHERE id = :id", id=int(ref))
        if found:
            return found[0]["id"]
        raise ValueError(f"No dog with id {ref}")
    name = str(ref).strip().lower()
    exact = rows(conn, "SELECT id, name, present FROM dogs WHERE lower(name) = :name ORDER BY present DESC, id", name=name)
    loose = exact or rows(conn, "SELECT id, name, present FROM dogs WHERE lower(name) LIKE :start ORDER BY present DESC, id", start=f"{name}%")
    here = [dog for dog in loose if dog["present"]] or loose
    if len(here) > 1:
        placed = [dog for dog in here if rows(conn, "SELECT 1 FROM dogs WHERE id = :id AND (section != '' OR EXISTS (SELECT 1 FROM feed_items f WHERE f.dog_id = dogs.id))", id=dog["id"])]
        here = placed if len(placed) == 1 else here
    if len(here) == 1:
        return here[0]["id"]
    if not here:
        raise ValueError(f"No dog called {ref}. Use list_dogs, or add_dog to add it.")
    raise ValueError(f"More than one dog matches {ref}: " + ", ".join(f"{dog['name']} (id {dog['id']})" for dog in here) + ". Pass the id.")


def flag_meanings(conn):
    found = rows(conn, "SELECT value FROM app_settings WHERE name = 'flag_meanings'")
    saved = json.loads(found[0]["value"]) if found and found[0]["value"] else {}
    return {flag: (saved.get(flag) or FLAG_FIXED.get(flag, "")) for flag in FLAG_COLORS}


def set_flag_meaning(conn, flag: str, meaning: str, by: str = ""):
    if flag not in FLAG_COLORS:
        raise ValueError(f"No tab color called {flag}")
    found = rows(conn, "SELECT value FROM app_settings WHERE name = 'flag_meanings'")
    saved = json.loads(found[0]["value"]) if found and found[0]["value"] else {}
    saved[flag] = meaning.strip()[:200]
    conn.execute(text("INSERT INTO app_settings (name, value) VALUES ('flag_meanings', :value) ON CONFLICT (name) DO UPDATE SET value = excluded.value"), {"value": json.dumps(saved)})
    record_change(conn, by, "feeding", f"The {flag} tab means: {saved[flag] or 'nothing set'}", "zone")
    return flag_meanings(conn)


def flag_notes(value):
    try:
        found = json.loads(value or "{}")
    except ValueError:
        return {}
    return {flag: note for flag, note in found.items() if flag in FLAG_COLORS and note} if isinstance(found, dict) else {}


def set_flag_note(conn, dog_id: int, flag: str, note: str, by: str = ""):
    if flag not in FLAG_COLORS:
        raise ValueError(f"No tab color called {flag}")
    found = rows(conn, "SELECT name, flag_notes FROM dogs WHERE id = :id", id=dog_id)[0]
    notes = flag_notes(found["flag_notes"])
    if note.strip():
        notes[flag] = note.strip()[:200]
    else:
        notes.pop(flag, None)
    conn.execute(text("UPDATE dogs SET flag_notes = :notes WHERE id = :id"), {"notes": json.dumps(notes), "id": dog_id})
    record_change(conn, by, "feeding", f"Tags: {flag} tab note {'is now ' + notes[flag] if flag in notes else 'cleared'}", "dog", dog_id, dog_id)
    return notes


def zone_names(conn):
    return [row["name"] for row in rows(conn, "SELECT name FROM sections ORDER BY position, id")]


def ensure_zone(conn, name: str):
    name = name.strip()
    if name and name != NO_ZONE and name not in zone_names(conn):
        position = rows(conn, "SELECT coalesce(max(position), 0) AS top FROM sections")[0]["top"] + 1
        conn.execute(text("INSERT INTO sections (name, position) VALUES (:name, :position)"), {"name": name, "position": position})
    return name


def set_zones(conn, names: list[str], by: str = ""):
    known = zone_names(conn)
    for position, name in enumerate([name.strip() for name in names if name.strip()], start=1):
        if name in known:
            conn.execute(text("UPDATE sections SET position = :position WHERE name = :name"), {"name": name, "position": position})
        else:
            conn.execute(text("INSERT INTO sections (name, position) VALUES (:name, :position)"), {"name": name, "position": position})
    if zone_names(conn) != known:
        record_change(conn, by, "feeding", "Spots now: " + ", ".join(zone_names(conn)), "zone")
    return zone_names(conn)


def rename_zone(conn, old: str, new: str, by: str = ""):
    new = new.strip()
    if not new:
        raise ValueError("The new name is empty")
    if new in zone_names(conn):
        raise ValueError(f"There is already a zone called {new}")
    conn.execute(text("UPDATE sections SET name = :new WHERE name = :old"), {"old": old, "new": new})
    conn.execute(text("UPDATE dogs SET section = :new WHERE section = :old"), {"old": old, "new": new})
    conn.execute(text("UPDATE board_tasks SET zone = :new WHERE zone = :old"), {"old": old, "new": new})
    record_change(conn, by, "feeding", f"Renamed spot {old} to {new}", "zone")


def remove_zone(conn, name: str):
    conn.execute(text("DELETE FROM sections WHERE name = :name"), {"name": name})
    conn.execute(text("UPDATE dogs SET section = '' WHERE section = :name"), {"name": name})


def sheet(conn, dog_id: int):
    return rows(conn, "SELECT id, meal, kind, spot, amount, what, note, unsure, position FROM feed_items WHERE dog_id = :id ORDER BY CASE meal WHEN 'am' THEN 0 ELSE 1 END, position, id", id=dog_id)


def item_line(item: dict):
    parts = [item["amount"], item["what"]]
    words = " ".join(part for part in parts if part).strip()
    return f"{item['spot']} · {words}" if item["spot"] and words else item["spot"] or words


MEAL_WORDS = {"am": r"morning|am|a\.m\.|breakfast", "pm": r"evening|pm|p\.m\.|dinner|supper|night", "both": r"each meal|every meal|both meals|both|am and pm|am ?/ ?pm|x ?2|2 ?x(?: ?(?:a )?day)?|twice(?: a day)?"}
AMOUNT = re.compile(r"(?i)^((?:half of\s+)?(?:\d+(?:[.,]\d+)?(?:\s+\d+/\d+)?|\d+/\d+|½|¼|¾|one|two|three|half|a)(?:\s+(?:cups?|patty|patties|pills?|tablets?|capsules?|scoops?|cans?|bags?|tbsp|tsp|ml|g|grams?|pieces?|portions?|handfuls?|slices?|treats?|drops?))?)(?:\s+(.*))?$")
MEDICINE = re.compile(r"(?i)\b(pills?|tablets?|capsules?|medicine|meds|medication|4cyte|drops)\b")


def sheet_text(items: list[dict]):
    lines, used = [], set()
    for index, item in enumerate(items):
        if index in used:
            continue
        twin = next((other for other, match in enumerate(items) if other not in used and other != index and item["meal"] == "am" and match["meal"] == "pm" and all(match[key] == item[key] for key in ("kind", "spot", "amount", "what", "note", "unsure"))), None)
        if twin is not None:
            used.add(twin)
        label = "Each meal" if twin is not None else MEALS[item["meal"]]
        head = f"{label}, {item['spot']}" if item["spot"] else label
        words = " ".join(part for part in (item["amount"], item["what"]) if part)
        if item["kind"] == "medicine" and not MEDICINE.search(words):
            words += " (medicine)"
        if item["kind"] == "extra":
            words += " (extra)"
        tail = (f". Note: {item['note']}" if item["note"] else "") + (f". Check with Lisa: {item['unsure']}" if item["unsure"] else "")
        lines.append(f"{head}: {words}{tail}")
    return "\n".join(lines)


def read_sheet(instructions: str):
    items = []
    for raw in instructions.splitlines():
        line = raw.strip().lstrip("-•*").strip()
        if not line:
            continue
        unsure, note = "", ""
        found = re.search(r"(?i)\.?\s*check with lisa:?\s*(.*)$", line)
        if found:
            unsure, line = found.group(1).strip() or "Check with Lisa", line[:found.start()].strip()
        found = re.search(r"(?i)\.?\s*note:\s*(.*)$", line)
        if found:
            note, line = found.group(1).strip(), line[:found.start()].strip()
        meals, spot = [], ""
        found = re.match(rf"(?i)^({'|'.join(MEAL_WORDS.values())})\s*(?:,\s*([^:]{{1,40}}?))?\s*[:\-–]\s*", line)
        if found:
            word = found.group(1).lower()
            meals = next([key] if key != "both" else ["am", "pm"] for key, pattern in MEAL_WORDS.items() if re.fullmatch(pattern, word))
            spot, line = (found.group(2) or "").strip(), line[found.end():]
        else:
            for key in ("both", "am", "pm"):
                found = re.search(rf"(?i)\b({MEAL_WORDS[key]})\b\.?", line)
                if found:
                    meals = ["am", "pm"] if key == "both" else [key]
                    if key == "both":
                        line = (line[:found.start()] + line[found.end():]).strip(" ,.")
                    break
        if not spot:
            found = re.search(r"(?i)(?:\(|\b(?:from|in)\s+)?\b(FR|F[1-6])\b\)?", line)
            if found:
                spot, line = found.group(1).upper(), (line[:found.start()] + line[found.end():]).strip(" ,.")
        kind = "food"
        if re.search(r"(?i)\s*\(medicine\)$", line):
            kind, line = "medicine", re.sub(r"(?i)\s*\(medicine\)$", "", line)
        elif re.search(r"(?i)\s*\(extra\)$", line):
            kind, line = "extra", re.sub(r"(?i)\s*\(extra\)$", "", line)
        elif MEDICINE.search(line):
            kind = "medicine"
        found = AMOUNT.match(line.strip())
        amount, what = (found.group(1).strip(), (found.group(2) or "").strip()) if found else ("", line.strip())
        if not meals and not amount and not spot:
            meals, kind = ["am", "pm"], "extra" if kind == "food" else kind
        elif not meals:
            meals = ["am", "pm"]
            unsure = unsure or "No meal written, so it shows in both"
        for meal in meals:
            items.append({"meal": meal, "kind": kind, "spot": spot, "amount": amount, "what": what, "note": note, "unsure": unsure})
    return items


def set_sheet(conn, dog_id: int, items: list[dict], feed_note: str | None = None, eats_last: bool | None = None, by: str = "", instructions: str | None = None):
    before = [f"{MEALS[item['meal']]}: {item_line(item)}" for item in sheet(conn, dog_id)]
    conn.execute(text("DELETE FROM feed_items WHERE dog_id = :id"), {"id": dog_id})
    for position, item in enumerate(items):
        meal = (item.get("meal") or "").strip().lower()
        if meal not in MEALS:
            raise ValueError(f"Each item needs meal am or pm, got {item.get('meal')!r}")
        kind = (item.get("kind") or "food").strip().lower()
        conn.execute(text("""INSERT INTO feed_items (dog_id, meal, kind, spot, amount, what, note, unsure, position)
            VALUES (:dog_id, :meal, :kind, :spot, :amount, :what, :note, :unsure, :position)"""), {
            "dog_id": dog_id,
            "meal": meal,
            "kind": kind if kind in KINDS else "food",
            "spot": (item.get("spot") or "").strip().upper()[:40],
            "amount": (item.get("amount") or "").strip()[:120],
            "what": (item.get("what") or "").strip()[:160],
            "note": (item.get("note") or "").strip(),
            "unsure": (item.get("unsure") or "").strip()[:240],
            "position": position,
        })
    saved = sheet(conn, dog_id)
    conn.execute(text("UPDATE dogs SET feeding_text = :text WHERE id = :id"), {"text": sheet_text(saved) if instructions is None else instructions.strip(), "id": dog_id})
    after = [f"{MEALS[item['meal']]}: {item_line(item)}" for item in saved]
    if after != before:
        record_change(conn, by, "feeding", "Feeding sheet now: " + ("; ".join(after) or "empty"), "dog", dog_id, dog_id)
    update_dog(conn, dog_id, feed_note=feed_note, eats_last=eats_last, by=by)


def update_dog(conn, dog_id: int, zone: str | None = None, flags: list[str] | None = None, departure: str | None = None, arrival: str | None = None, feed_note: str | None = None, eats_last: bool | None = None, checked_in: bool | None = None, arrival_time: str | None = None, departure_time: str | None = None, arrival_spot: str | None = None, by: str = ""):
    changes = {}
    if arrival_spot is not None:
        changes["arrival_spot"] = arrival_spot.strip()[:80]
    if arrival_time is not None:
        changes["arrival_time"] = parse_time(arrival_time)
    if departure_time is not None:
        changes["departure_time"] = parse_time(departure_time)
    if zone is not None:
        changes["section"] = ensure_zone(conn, zone) if zone.strip() != NO_ZONE else ""
    if flags is not None:
        changes["flags"] = ",".join(flag for flag in dict.fromkeys(flag.strip().lower() for flag in flags) if flag in FLAG_COLORS)
    if departure is not None:
        changes["departure"] = date.fromisoformat(departure) if departure else None
    if arrival is not None:
        changes["arrival"] = date.fromisoformat(arrival) if arrival else None
    if feed_note is not None:
        changes["feed_note"] = feed_note.strip()
    if eats_last is not None:
        changes["eats_last"] = bool(eats_last)
    if checked_in is not None:
        changes["present"] = bool(checked_in)
    if changes:
        before = rows(conn, f"SELECT {', '.join(changes)} FROM dogs WHERE id = :id", id=dog_id)[0]
        conn.execute(text(f"UPDATE dogs SET {', '.join(f'{key} = :{key}' for key in changes)} WHERE id = :id"), {**changes, "id": dog_id})
        moved = [key for key in changes if (before[key] or None) != (changes[key] or None)]
        if moved:
            area = "in_out" if set(moved) <= {"arrival", "arrival_time", "arrival_spot", "departure", "departure_time", "present"} else "feeding"
            record_change(conn, by, area, "; ".join(f"{DOG_FIELDS[key]}: {shown(before[key])} → {shown(changes[key])}" for key in moved), "dog", dog_id, dog_id)


def add_dog(conn, name: str, zone: str = "", arrival: str = "", departure: str = "", feed_note: str = "", arrival_time: str = "", departure_time: str = "", today: date | None = None, by: str = ""):
    name = name.strip()
    if not name:
        raise ValueError("A dog needs a name")
    arrives = date.fromisoformat(arrival) if arrival else None
    conn.execute(text("""INSERT INTO dogs (name, section, size, owner_name, owner_phone, owner_email, notes, share_token, cover_key, cover_crop, present, flags, feed_note, eats_last, arrival, departure)
        VALUES (:name, :zone, '', '', '', '', '', :token, '', '', :present, '', :feed_note, false, :arrival, :departure)"""), {
        "present": not arrives or not today or arrives <= today,
        "name": name,
        "token": secrets.token_urlsafe(16),
        "zone": ensure_zone(conn, zone) if zone else "",
        "feed_note": feed_note.strip(),
        "arrival": arrives,
        "departure": date.fromisoformat(departure) if departure else None,
    })
    dog_id = rows(conn, "SELECT max(id) AS id FROM dogs WHERE name = :name", name=name)[0]["id"]
    update_dog(conn, dog_id, arrival_time=arrival_time or None, departure_time=departure_time or None)
    record_change(conn, by, "feeding", f"Added {name} to the board" + (f" in {zone}" if zone else ""), "dog", dog_id, dog_id)
    return dog_id


def set_status(conn, day: date, meal: str, dog_ids: list[int], status: str, by: str, note: str | None = None):
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    for dog_id in dog_ids:
        found = rows(conn, "SELECT id, status FROM board_cards WHERE day = :day AND meal = :meal AND dog_id = :dog", day=day, meal=meal, dog=dog_id)
        if not found or found[0]["status"] != status:
            record_change(conn, by, "feeding", f"Marked {STATUSES[status]}", "dog", dog_id, dog_id, routine=True)
        values = {"day": day, "meal": meal, "dog": dog_id, "status": status, "by": by, "now": datetime.now().astimezone()}
        if found:
            conn.execute(text("UPDATE board_cards SET status = :status, updated_by = :by, updated_at = :now" + (", note = :note" if note is not None else "") + " WHERE id = :id"), {**values, "id": found[0]["id"], "note": note})
        else:
            conn.execute(text("INSERT INTO board_cards (day, meal, dog_id, status, note, restocked, updated_by, updated_at) VALUES (:day, :meal, :dog, :status, :note, false, :by, :now)"), {**values, "note": note or ""})


def set_card_note(conn, day: date, meal: str, dog_id: int, note: str, by: str):
    found = rows(conn, "SELECT status FROM board_cards WHERE day = :day AND meal = :meal AND dog_id = :dog", day=day, meal=meal, dog=dog_id)
    set_status(conn, day, meal, [dog_id], found[0]["status"] if found else "pending", by, note=note)
    record_change(conn, by, "feeding", f"Note for this round: {note.strip()}" if note.strip() else "Cleared the note for this round", "dog", dog_id, dog_id)


def set_restocked(conn, day: date, meal: str, dog_ids: list[int] | None, by: str):
    board = build_board(conn, day, meal)
    waiting = [card["dog_id"] for card in board["restock"]]
    for dog_id in waiting if dog_ids is None else [dog for dog in dog_ids if dog in waiting]:
        conn.execute(text("UPDATE board_cards SET restocked = true, updated_by = :by WHERE day = :day AND meal = :meal AND dog_id = :dog"), {"day": day, "meal": meal, "dog": dog_id, "by": by})
        record_change(conn, by, "feeding", "Moved the next portion to the fridge", "dog", dog_id, dog_id, routine=True)


def build_board(conn, day: date, meal: str, cover=None):
    dogs = rows(conn, """SELECT d.id, d.name, d.section, d.board_order, d.flags, d.flag_notes, d.feed_note, d.eats_last, d.arrival, d.departure, d.arrival_time, d.departure_time, d.present, d.cover_photo_id, d.cover_key,
        (SELECT p.thumb_key FROM dog_photos p WHERE p.id = d.cover_photo_id) AS cover_thumb,
        (SELECT p.thumb_key FROM dog_photos p WHERE p.dog_id = d.id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL ORDER BY coalesce(p.taken_at, p.created_at), p.id LIMIT 1) AS first_thumb
        FROM dogs d WHERE d.present OR (d.arrival = :day AND (d.left_at IS NULL OR (d.left_at AT TIME ZONE :tz)::date < :day)) ORDER BY lower(d.name), d.id""", day=day, tz=TZ.key)
    dogs = [dog for dog in dogs if in_round(dog, day, meal) and dog["section"] not in HIDDEN_ZONES]
    items = {}
    for item in rows(conn, "SELECT dog_id, id, meal, kind, spot, amount, what, note, unsure, position FROM feed_items ORDER BY position, id"):
        items.setdefault(item["dog_id"], []).append(item)
    cards = {card["dog_id"]: card for card in rows(conn, "SELECT dog_id, status, note, restocked, updated_by, updated_at FROM board_cards WHERE day = :day AND meal = :meal", day=day, meal=meal)}
    zones = [zone for zone in zone_names(conn) if zone not in HIDDEN_ZONES]
    placed, unplaced = {}, []
    for dog in dogs:
        dog_items = items.get(dog["id"], [])
        if not dog["section"] and not dog_items:
            unplaced.append({"dog_id": dog["id"], "name": dog["name"]})
            continue
        now_items = [item for item in dog_items if item["meal"] == meal]
        other = "pm" if meal == "am" else "am"
        state = cards.get(dog["id"], {})
        leaving = dog["departure"] == day
        flags = flag_list(dog["flags"])
        if leaving and LEAVING_FLAG not in flags:
            flags.insert(0, LEAVING_FLAG)
        card = {
            "dog_id": dog["id"],
            "name": dog["name"],
            "zone": dog["section"] or NO_ZONE,
            "flags": flags,
            "own_flags": flag_list(dog["flags"]),
            "flag_notes": flag_notes(dog["flag_notes"]),
            "leaving_today": leaving,
            "arrived_today": dog["arrival"] == day,
            "arrival": dog["arrival"].isoformat() if dog["arrival"] else None,
            "departure": dog["departure"].isoformat() if dog["departure"] else None,
            "arrival_time": clock(dog["arrival_time"]),
            "departure_time": clock(dog["departure_time"]),
            "feed_note": dog["feed_note"],
            "eats_last": bool(dog["eats_last"]),
            "has_sheet": bool(dog_items),
            "eats_now": bool(now_items),
            "status": (state.get("status") or "pending") if now_items else None,
            "card_note": state.get("note") or "",
            "updated_by": state.get("updated_by") or "",
            "updated_at": state["updated_at"].isoformat(timespec="minutes") if state.get("updated_at") and hasattr(state["updated_at"], "isoformat") else (str(state["updated_at"]) if state.get("updated_at") else None),
            "needs_restock": any("FR" in item["spot"] for item in now_items if item["kind"] == "food"),
            "restocked": bool(state.get("restocked")),
            "feed": [{key: item[key] for key in ("id", "kind", "spot", "amount", "what", "note", "unsure")} | {"line": item_line(item)} for item in now_items],
            "other_meal": [item_line(item) for item in dog_items if item["meal"] == other],
            "unsure": [item["unsure"] for item in now_items if item["unsure"]],
            "thumb_key": (dog["cover_key"] if dog["cover_key"] and dog["cover_photo_id"] else None) or dog["cover_thumb"] or dog["first_thumb"],
        }
        placed.setdefault(card["zone"], []).append(card)
    orders = {dog["id"]: dog["board_order"] for dog in dogs}
    order = [zone for zone in zones if zone in placed] + [zone for zone in placed if zone not in zones and zone != NO_ZONE] + ([NO_ZONE] if NO_ZONE in placed else [])
    lanes = []
    for zone in order:
        members = sorted(placed[zone], key=lambda card: (orders.get(card["dog_id"]) or 10 ** 6, card["eats_last"], card["name"].lower()))
        lanes.append({"name": zone, "cards": members})
    for zone in zones:
        if zone not in placed:
            lanes.append({"name": zone, "cards": []})
    everyone = [card for lane in lanes for card in lane["cards"]]
    eating = [card for card in everyone if card["eats_now"]]
    counts = {status: sum(1 for card in eating if card["status"] == status) for status in STATUSES}
    restock = [{"dog_id": card["dog_id"], "name": card["name"], "zone": card["zone"]} for card in eating if card["status"] == "fed" and card["needs_restock"] and not card["restocked"]]
    board = {
        "day": day.isoformat(),
        "meal": meal,
        "meal_label": MEALS[meal],
        "zones": lanes,
        "counts": counts,
        "eating": len(eating),
        "not_eating_now": [card["name"] for card in everyone if not card["eats_now"]],
        "restock": restock,
        "not_on_board": unplaced,
        "leaving_today": [card["name"] for card in everyone if card["leaving_today"]],
        "rounds": {"morning_starts": clock(MORNING_START), "evening_starts": clock(EVENING_START)},
    }
    board["version"] = hashlib.sha1(json.dumps(board, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return board


def here_now(conn, day: date):
    dogs = rows(conn, """SELECT d.id, d.name, d.section, d.board_order, d.flags, d.flag_notes, d.feed_note, d.arrival, d.departure, d.arrival_time, d.departure_time, d.cover_photo_id, d.cover_key,
        (SELECT p.thumb_key FROM dog_photos p WHERE p.id = d.cover_photo_id) AS cover_thumb,
        (SELECT p.thumb_key FROM dog_photos p WHERE p.dog_id = d.id AND p.archived_at IS NULL AND p.quality_hidden_at IS NULL ORDER BY coalesce(p.taken_at, p.created_at), p.id LIMIT 1) AS first_thumb
        FROM dogs d WHERE d.present AND coalesce(d.section, '') <> ALL(:hidden) ORDER BY lower(d.name), d.id""", hidden=list(HIDDEN_ZONES))
    zones = [zone for zone in zone_names(conn) if zone not in HIDDEN_ZONES]
    photos, counts = {}, {}
    for photo in rows(conn, """SELECT dog_id, thumb_key, total FROM (SELECT dog_id, thumb_key, count(*) OVER (PARTITION BY dog_id) AS total,
        row_number() OVER (PARTITION BY dog_id ORDER BY coalesce(taken_at, created_at) DESC, id DESC) AS place
        FROM dog_photos WHERE archived_at IS NULL AND quality_hidden_at IS NULL AND dog_id = ANY(:ids)) found WHERE place <= 6 ORDER BY dog_id, place""", ids=[dog["id"] for dog in dogs] or [0]):
        photos.setdefault(photo["dog_id"], []).append(photo["thumb_key"])
        counts[photo["dog_id"]] = photo["total"]
    placed = {}
    for dog in dogs:
        flags = flag_list(dog["flags"])
        if dog["departure"] == day and LEAVING_FLAG not in flags:
            flags.insert(0, LEAVING_FLAG)
        placed.setdefault(dog["section"] or NO_ZONE, []).append({
            "dog_id": dog["id"], "name": dog["name"], "flags": flags, "order": dog["board_order"] or 10 ** 6,
            "arrival": dog["arrival"].isoformat() if dog["arrival"] else None, "departure": dog["departure"].isoformat() if dog["departure"] else None,
            "zone": dog["section"] or NO_ZONE, "arrival_time": clock(dog["arrival_time"]), "departure_time": clock(dog["departure_time"]),
            "flag_notes": flag_notes(dog["flag_notes"]), "care": dog["feed_note"] or "", "photos": photos.get(dog["id"], []), "photo_count": counts.get(dog["id"], 0),
            "leaving_today": dog["departure"] == day, "arrived_today": dog["arrival"] == day, "daycare": bool(dog["arrival"]) and dog["arrival"] == dog["departure"],
            "thumb_key": (dog["cover_key"] if dog["cover_key"] and dog["cover_photo_id"] else None) or dog["cover_thumb"] or dog["first_thumb"],
        })
    order = zones + [zone for zone in placed if zone not in zones and zone != NO_ZONE] + ([NO_ZONE] if NO_ZONE in placed else [])
    lanes = [{"name": zone, "dogs": sorted(placed.get(zone, []), key=lambda dog: (dog["order"], dog["name"].lower()))} for zone in order if placed.get(zone) or zone not in DAYCARE_ZONES]
    return {"zones": lanes, "total": len(dogs), "leaving": sum(1 for dog in dogs if dog["departure"] == day), "arrived": sum(1 for dog in dogs if dog["arrival"] == day)}


def roll_tasks(conn, day: date, meal: str):
    conn.execute(text("UPDATE board_tasks SET round_day = :day, round_meal = :meal WHERE round_day IS NULL"), {"day": day, "meal": meal})
    again = rows(conn, """SELECT id FROM board_tasks WHERE "column" = 'done' AND repeat IN (:meal, 'both')
        AND (round_day < :day OR (round_day = :day AND round_meal = 'am' AND :meal = 'pm')) ORDER BY position, id""", day=day, meal=meal)
    for task in again:
        place_task(conn, task["id"], "todo", None)
        conn.execute(text("UPDATE board_tasks SET round_day = :day, round_meal = :meal, done_at = NULL, updated_at = :now WHERE id = :id"), {"day": day, "meal": meal, "now": datetime.now().astimezone(), "id": task["id"]})


def carried(round_day: date | None, round_meal: str | None, day: date, meal: str):
    if not KANBAN_LATE_TAGS or not round_day or (round_day, round_meal == "pm") >= (day, meal == "pm"):
        return None
    if round_day == day:
        return "From this morning"
    if round_day == day - timedelta(days=1):
        return "From last night" if round_meal == "pm" and meal == "am" else "From yesterday"
    return f"From {round_day:%b %-d}"


def tasks(conn, tz=None):
    day, meal = current_round(tz or TZ)
    roll_tasks(conn, day, meal)
    since = round_window(*recent_rounds(tz or TZ, KANBAN_DONE_ROUNDS - 1)[-1], tz or TZ)[0]
    found = rows(conn, """SELECT t.id, t.title, t.note, t."column" AS col, t.color, t.dog_id, d.name AS dog, t.zone, t.due, t.position, t.created_by, t.assignee, t.planned_at, t.updated_at, t.repeat, t.round_day, t.round_meal
        FROM board_tasks t LEFT JOIN dogs d ON d.id = t.dog_id
        WHERE t."column" != 'done' OR t.done_at >= :since
        ORDER BY t.position, t.id""", since=since)
    return {key: [{
        "rank": rank,
        "id": task["id"],
        "title": task["title"],
        "note": task["note"],
        "color": task["color"],
        "dog_id": task["dog_id"],
        "dog": task["dog"],
        "zone": task["zone"],
        "due": task["due"].isoformat() if task["due"] else None,
        "by": task["created_by"],
        "assignee": task["assignee"] or None,
        "at": clock(task["planned_at"]),
        "repeat": task["repeat"] or None,
        "repeat_label": REPEATS[task["repeat"]] if task["repeat"] else None,
        "carried": carried(task["round_day"], task["round_meal"], day, meal) if task["col"] != "done" else None,
    } for rank, task in enumerate([task for task in found if task["col"] == key], start=1)] for key in COLUMNS}


def place_task(conn, task_id: int, column: str, index: int | None):
    others = [row["id"] for row in rows(conn, 'SELECT id FROM board_tasks WHERE "column" = :col AND id != :id ORDER BY position, id', col=column, id=task_id)]
    index = len(others) if index is None else max(0, min(index, len(others)))
    others.insert(index, task_id)
    for position, other in enumerate(others, start=1):
        conn.execute(text('UPDATE board_tasks SET position = :position, "column" = :col WHERE id = :id'), {"position": position, "col": column, "id": other})


def add_task(conn, title: str, column: str = "todo", note: str = "", dog_id: int | None = None, zone: str = "", due: str = "", color: str = "", by: str = "", position: int | None = None, assignee: str = "", planned_at: str = "", repeat: str = ""):
    title = title.strip()
    if not title:
        raise ValueError("A task needs a title")
    if column not in COLUMNS:
        raise ValueError(f"column must be one of {', '.join(COLUMNS)}")
    if repeat not in REPEATS:
        raise ValueError("repeat must be am, pm, both or empty")
    assignee = ensure_person(conn, assignee, by)
    day, meal = current_round(TZ)
    last = rows(conn, 'SELECT coalesce(max(position), 0) AS top FROM board_tasks WHERE "column" = :col', col=column)[0]["top"] + 1
    conn.execute(text("""INSERT INTO board_tasks (title, note, "column", color, dog_id, zone, due, position, created_by, assignee, created_at, updated_at, repeat, round_day, round_meal, done_at)
        VALUES (:title, :note, :col, :color, :dog_id, :zone, :due, :position, :by, :assignee, :now, :now, :repeat, :day, :meal, :done_at)"""), {
        "repeat": repeat, "day": day, "meal": meal, "done_at": datetime.now().astimezone() if column == "done" else None,
        "assignee": assignee,
        "title": title[:200], "note": note.strip(), "col": column, "color": color if color in FLAG_COLORS else "", "dog_id": dog_id,
        "zone": zone.strip(), "due": date.fromisoformat(due) if due else None, "position": last, "by": by, "now": datetime.now().astimezone(),
    })
    task_id = rows(conn, "SELECT max(id) AS id FROM board_tasks")[0]["id"]
    if planned_at:
        conn.execute(text("UPDATE board_tasks SET planned_at = :at WHERE id = :id"), {"at": parse_time(planned_at), "id": task_id})
    if position is not None:
        place_task(conn, task_id, column, position - 1)
    if column == "done":
        conn.execute(text("INSERT INTO board_task_done (task_id, title, assignee, done_at) SELECT id, title, assignee, done_at FROM board_tasks WHERE id = :id"), {"id": task_id})
    record_change(conn, by, "tasks", f"Added task: {title[:200]}" + (f" for {assignee.strip()}" if assignee.strip() else ""), "task", task_id, dog_id)
    return task_id


def update_task(conn, task_id: int, title: str | None = None, column: str | None = None, note: str | None = None, dog_id: int | None = None, clear_dog: bool = False, zone: str | None = None, due: str | None = None, color: str | None = None, position: int | None = None, assignee: str | None = None, planned_at: str | None = None, by: str = "", repeat: str | None = None):
    roll_tasks(conn, *current_round(TZ))
    found = rows(conn, 'SELECT t."column" AS col, t.position, t.title, t.note, t.dog_id, d.name AS dog, t.zone, t.due, t.color, t.assignee, t.planned_at, t.repeat FROM board_tasks t LEFT JOIN dogs d ON d.id = t.dog_id WHERE t.id = :id', id=task_id)
    if not found:
        raise ValueError(f"No task with id {task_id}")
    if column is not None and column not in COLUMNS:
        raise ValueError(f"column must be one of {', '.join(COLUMNS)}")
    if repeat is not None and repeat not in REPEATS:
        raise ValueError("repeat must be am, pm, both or empty")
    if column is not None and column != found[0]["col"]:
        conn.execute(text("UPDATE board_tasks SET done_at = :at WHERE id = :id"), {"at": datetime.now().astimezone() if column == "done" else None, "id": task_id})
        if column == "done":
            conn.execute(text("INSERT INTO board_task_done (task_id, title, assignee, done_at) SELECT id, title, assignee, done_at FROM board_tasks WHERE id = :id"), {"id": task_id})
    if position is not None or (column is not None and column != found[0]["col"]):
        place_task(conn, task_id, column or found[0]["col"], position - 1 if position is not None else (0 if column == "done" else None))
        column = None
    changes = {}
    if title is not None:
        changes["title"] = title.strip()[:200]
    if note is not None:
        changes["note"] = note.strip()
    if dog_id is not None or clear_dog:
        changes["dog_id"] = None if clear_dog else dog_id
    if zone is not None:
        changes["zone"] = zone.strip()
    if due is not None:
        changes["due"] = date.fromisoformat(due) if due else None
    if color is not None:
        changes["color"] = color if color in FLAG_COLORS else ""
    if assignee is not None:
        changes["assignee"] = ensure_person(conn, assignee, by)
    if planned_at is not None:
        changes["planned_at"] = parse_time(planned_at)
    if repeat is not None:
        changes["repeat"] = repeat
    changes["updated_at"] = datetime.now().astimezone()
    params = {key.strip('"'): value for key, value in changes.items()}
    conn.execute(text(f"UPDATE board_tasks SET {', '.join(f'{key} = :{key.strip(chr(34))}' for key in changes)} WHERE id = :id"), {**params, "id": task_id})
    after = rows(conn, 'SELECT t."column" AS col, t.position, t.title, t.note, t.dog_id, d.name AS dog, t.zone, t.due, t.color, t.assignee, t.planned_at, t.repeat FROM board_tasks t LEFT JOIN dogs d ON d.id = t.dog_id WHERE t.id = :id', id=task_id)[0]
    before = found[0]
    edits = [f"{TASK_FIELDS[key]}: {shown(before[key])} → {shown(after[key])}" for key in TASK_FIELDS if (before[key] or None) != (after[key] or None)]
    if after["repeat"] != before["repeat"]:
        edits.append(f"Repeats: {REPEATS[before['repeat']]} → {REPEATS[after['repeat']]}")
    if after["col"] == before["col"] and after["position"] != before["position"]:
        edits.append(f"Priority: #{before['position']} → #{after['position']}")
    if edits:
        record_change(conn, by, "tasks", f"{after['title']}: " + "; ".join(edits), "task", task_id, after["dog_id"])
    if after["col"] != before["col"]:
        record_change(conn, by, "tasks", f"Moved {after['title']} to {COLUMNS[after['col']]}", "task", task_id, after["dog_id"], routine=True)


def delete_task(conn, task_id: int, by: str = ""):
    found = rows(conn, "SELECT title, dog_id FROM board_tasks WHERE id = :id", id=task_id)
    if found:
        record_change(conn, by, "tasks", f"Deleted task: {found[0]['title']}", "task", task_id, found[0]["dog_id"])
    conn.execute(text("DELETE FROM board_tasks WHERE id = :id"), {"id": task_id})


def stamp_local(value):
    return value.astimezone(TZ).time() if value else None


def move_done(dog, kind: str, day: date, today: date):
    if kind == "arrives":
        return bool(dog["arrived_at"]) and dog["arrived_at"].astimezone(TZ).date() >= day
    if dog["left_at"] and dog["left_at"].astimezone(TZ).date() >= day:
        return not dog["present"]
    return day == today and not dog["present"]


def mark_move(conn, dog_id: int, kind: str, done: bool = True, by: str = "", now: datetime | None = None, reason: str = ""):
    if kind not in ("arrives", "leaves"):
        raise ValueError("kind is arrives or leaves")
    now = now or local_now(TZ)
    today = now.astimezone(TZ).date()
    found = rows(conn, "SELECT id, name, present, arrival, departure, arrived_at, left_at, arrival_was, departure_was FROM dogs WHERE id = :id", id=dog_id)
    if not found:
        raise ValueError("No such dog")
    dog = found[0]
    changes, what = {}, ""
    if kind == "arrives" and done:
        changes = {"arrived_at": now, "present": True, "left_at": None}
        if not dog["arrival"] or dog["arrival"] > today:
            changes["arrival"], changes["arrival_was"] = today, dog["arrival"]
        what = f"Arrived at {clock(now.astimezone(TZ).time())}" + (f" (was due {shown(dog['arrival'])})" if "arrival" in changes and dog["arrival"] else "")
    elif kind == "arrives":
        if not dog["arrived_at"]:
            return dog_id
        changes = {"arrived_at": None}
        if dog["arrival_was"]:
            changes["arrival"], changes["arrival_was"] = dog["arrival_was"], None
        what = "Arrival mark taken off (not here yet)" + (f", due {shown(dog['arrival_was'])} again" if dog["arrival_was"] else "")
    elif done:
        changes = {"left_at": now, "present": False}
        if not dog["departure"] or dog["departure"] > today:
            changes["departure"], changes["departure_was"] = today, dog["departure"]
        what = f"Went home at {clock(now.astimezone(TZ).time())}" + (f" (was due {shown(dog['departure'])})" if "departure" in changes and dog["departure"] else "")
    else:
        if dog["present"] and not dog["left_at"]:
            return dog_id
        changes = {"left_at": None, "present": True}
        if dog["departure_was"]:
            changes["departure"], changes["departure_was"] = dog["departure_was"], None
        what = "Still here (gone home mark taken off)" + (f", goes home {shown(dog['departure_was'])} again" if dog["departure_was"] else "")
    conn.execute(text(f"UPDATE dogs SET {', '.join(f'{key} = :{key}' for key in changes)} WHERE id = :id"), {**changes, "id": dog_id})
    if done:
        conn.execute(text("INSERT INTO dog_visits (dog_id, action, person) VALUES (:id, :action, :person)"), {"id": dog_id, "action": "check_in" if kind == "arrives" else "check_out", "person": (by or "")[:120]})
    record_change(conn, by, "in_out", what + (f". Why: {reason.strip()[:300]}" if reason.strip() else ""), "dog", dog_id, dog_id)
    return dog_id


def movements(conn, start: date, days: int = 7):
    end = start + timedelta(days=max(1, days) - 1)
    found = rows(conn, """SELECT id, name, section, arrival_spot, present, arrival, departure, arrival_time, departure_time, feed_note, arrived_at, left_at FROM dogs
        WHERE (arrival BETWEEN :start AND :end) OR (departure BETWEEN :start AND :end) ORDER BY lower(name), id""", start=start, end=end)
    notes = {}
    for note in rows(conn, "SELECT id, dog_id, kind, text, author, created_at FROM move_notes WHERE dog_id = ANY(:ids) ORDER BY created_at, id", ids=[dog["id"] for dog in found] or [0]):
        notes.setdefault(note["dog_id"], []).append({"id": note["id"], "kind": note["kind"], "text": note["text"], "by": note["author"], "at": note["created_at"].isoformat(timespec="minutes")})
    events = []
    for dog in [dog for dog in found if dog["section"] not in HIDDEN_ZONES]:
        for kind, day, moment in (("arrives", dog["arrival"], dog["arrival_time"]), ("leaves", dog["departure"], dog["departure_time"])):
            if day and start <= day <= end:
                events.append({
                    "day": day.isoformat(), "kind": kind, "time": clock(moment), "sort": moment or time(23, 59, 59), "dog_id": dog["id"], "name": dog["name"],
                    "zone": dog["section"] or None, "goes_to": (dog["arrival_spot"] or dog["section"] or None) if kind == "arrives" else None,
                    "is_in": (dog["section"] or None) if kind == "leaves" else None, "checked_in": bool(dog["present"]),
                    "done": move_done(dog, kind, day, start), "done_at": clock(stamp_local(dog["arrived_at"] if kind == "arrives" else dog["left_at"])) if move_done(dog, kind, day, start) else None,
                    "notes": [note for note in notes.get(dog["id"], []) if note["kind"] in ("any", kind)],
                })
    events.sort(key=lambda event: (event["day"], event["sort"], event["kind"] != "leaves", event["name"].lower()))
    by_day = {}
    for event in events:
        event.pop("sort")
        by_day.setdefault(event["day"], []).append(event)
    return [{"day": (start + timedelta(days=offset)).isoformat(), "events": by_day.get((start + timedelta(days=offset)).isoformat(), [])} for offset in range((end - start).days + 1)]



def shift_plan():
    plan = []
    for part in os.getenv("SHIFTS", "Morning 7:00-12:00, Afternoon 13:00-18:00").split(","):
        found = re.fullmatch(r"\s*(.+?)\s+(\S+)\s*-\s*(\S+)\s*", part)
        if found:
            plan.append({"name": found.group(1), "starts": parse_time(found.group(2)), "ends": parse_time(found.group(3))})
    return plan


def shift_named(name: str):
    for shift in shift_plan():
        if shift["name"].lower() == (name or "").strip().lower():
            return shift
    raise ValueError("No shift called " + repr(name) + ". Shifts: " + ", ".join(shift["name"] for shift in shift_plan()))


def ensure_person(conn, name: str, by: str = "", area: str = "tasks"):
    name = " ".join(name.split())[:120]
    if not name:
        return ""
    found = rows(conn, "SELECT name FROM people WHERE lower(name) = lower(:name)", name=name)
    if found:
        return found[0]["name"]
    conn.execute(text("INSERT INTO people (name, role, pin_hash, active, failed_attempts, created_at) VALUES (:name, 'staff', '', true, 0, :now)"), {"name": name, "now": datetime.now().astimezone()})
    record_change(conn, by, area, f"Added {name} to the team, with no PIN yet", "person")
    return name


def crew_names(conn):
    return [row["name"] for row in rows(conn, "SELECT name FROM people WHERE active ORDER BY lower(name)")]


def shifts(conn, start: date, days: int = 7, now: datetime | None = None):
    end = start + timedelta(days=max(1, days) - 1)
    people = rows(conn, "SELECT id, day, shift, person, checked_in_at, checked_out_at, note FROM shift_people WHERE day BETWEEN :start AND :end ORDER BY lower(person)", start=start, end=end)
    open_tasks = rows(conn, """SELECT t.id, t.title, t."column" AS col, t.assignee, d.name AS dog FROM board_tasks t LEFT JOIN dogs d ON d.id = t.dog_id WHERE t."column" != 'done' AND t.assignee != '' ORDER BY t.position, t.id""")
    plan = shift_plan()
    result = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        day_shifts = []
        for shift in plan:
            here = [person for person in people if person["day"] == day and person["shift"] == shift["name"]]
            live = bool(now and now.date() == day and shift["starts"] <= now.time() < shift["ends"])
            day_shifts.append({
                "name": shift["name"], "starts": clock(shift["starts"]), "ends": clock(shift["ends"]), "now": live,
                "people": [{
                    "id": person["id"], "name": person["person"], "note": person["note"],
                    "checked_in": clock(person["checked_in_at"].astimezone(now.tzinfo).time()) if person["checked_in_at"] and now else (str(person["checked_in_at"]) if person["checked_in_at"] else None),
                    "checked_out": clock(person["checked_out_at"].astimezone(now.tzinfo).time()) if person["checked_out_at"] and now else (str(person["checked_out_at"]) if person["checked_out_at"] else None),
                    "tasks": [{"id": task["id"], "title": task["title"], "column": task["col"], "dog": task["dog"]} for task in open_tasks if task["assignee"].lower() == person["person"].lower()],
                } for person in here],
            })
        result.append({"day": day.isoformat(), "shifts": day_shifts})
    return result


def on_shift(conn, now: datetime):
    today = [shift for shift in shifts(conn, now.date(), 1, now)[0]["shifts"] if shift["now"]]
    return [{"shift": shift["name"], "name": person["name"], "checked_in": person["checked_in"]} for shift in today for person in shift["people"] if person["checked_in"] and not person["checked_out"]]


def join_shift(conn, day: date, shift: str, person: str, note: str = "", by: str = ""):
    name, person = shift_named(shift)["name"], ensure_person(conn, person, by, "shifts")
    if not person:
        raise ValueError("Who is helping? Give a name")
    found = rows(conn, "SELECT id FROM shift_people WHERE day = :day AND shift = :shift AND lower(person) = lower(:person)", day=day, shift=name, person=person)
    if found:
        return found[0]["id"]
    conn.execute(text("INSERT INTO shift_people (day, shift, person, note, created_at) VALUES (:day, :shift, :person, :note, :now)"), {"day": day, "shift": name, "person": person[:120], "note": note.strip(), "now": datetime.now().astimezone()})
    record_change(conn, by or person, "shifts", f"{person} signed up for {name} on {day:%b %-d}", "shift", routine=True)
    return rows(conn, "SELECT max(id) AS id FROM shift_people")[0]["id"]


def mark_shift(conn, day: date, shift: str, person: str, action: str, by: str = ""):
    entry = join_shift(conn, day, shift, person, by=by)
    column = {"in": "checked_in_at", "out": "checked_out_at"}.get(action)
    if action == "leave":
        conn.execute(text("DELETE FROM shift_people WHERE id = :id"), {"id": entry})
    elif column:
        conn.execute(text(f"UPDATE shift_people SET {column} = :now WHERE id = :id"), {"now": datetime.now().astimezone(), "id": entry})
    else:
        raise ValueError("action must be in, out or leave")
    record_change(conn, by or person, "shifts", f"{person} " + {"in": "checked in", "out": "checked out", "leave": "left"}[action] + f" for {shift_named(shift)['name']} on {day:%b %-d}", "shift", routine=True)



def add_move_note(conn, dog_id: int, note: str, kind: str = "any", by: str = ""):
    note = note.strip()
    if not note:
        raise ValueError("The note is empty")
    kind = kind if kind in ("arrives", "leaves") else "any"
    conn.execute(text("INSERT INTO move_notes (dog_id, kind, text, author, created_at) VALUES (:dog, :kind, :text, :by, :now)"), {"dog": dog_id, "kind": kind, "text": note, "by": by[:120], "now": datetime.now().astimezone()})
    record_change(conn, by, "in_out", f"Note: {note}", "dog", dog_id, dog_id)
    return rows(conn, "SELECT max(id) AS id FROM move_notes")[0]["id"]


def delete_move_note(conn, note_id: int, by: str = ""):
    found = rows(conn, "SELECT dog_id, text FROM move_notes WHERE id = :id", id=note_id)
    if found:
        record_change(conn, by, "in_out", f"Removed note: {found[0]['text']}", "dog", found[0]["dog_id"], found[0]["dog_id"])
    conn.execute(text("DELETE FROM move_notes WHERE id = :id"), {"id": note_id})


def done_between(conn, start: datetime, end: datetime):
    return [{"id": row["task_id"], "title": row["title"], "assignee": row["assignee"] or None, "done_at": row["done_at"].isoformat(timespec="minutes")} for row in rows(conn, "SELECT task_id, title, assignee, done_at FROM board_task_done WHERE done_at >= :start AND done_at < :end ORDER BY done_at", start=start, end=end)]


def round_window(day: date, meal: str, tz):
    start = datetime.combine(day, MORNING_START if meal == "am" else EVENING_START, tz)
    following = next_round(day, meal)
    end = datetime.combine(following[0], MORNING_START if following[1] == "am" else EVENING_START, tz)
    return start, end
