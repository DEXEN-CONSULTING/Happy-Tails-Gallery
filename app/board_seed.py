"""The first feeding board, from the kennel cards on the board on Dec 22, 2026. Runs once, on the first start that has the board."""

from datetime import date

import board_core as core
from sqlalchemy import text

SEED_KEY = "board_seed"
SEED_VERSION = "2026-12-22"
DAY = date(2026, 12, 22)
SPLIT = "Card says x2: read as the day's total, half each meal. Confirm with Lisa."
ZONES = ["Holiday Room", "#2", "#3", "#5", "#5-1", "Husky Yard", "Upstairs", "Daycare"]


def food(meal, spot, amount, what="", note="", unsure="", kind="food"):
    return {"meal": meal, "spot": spot, "amount": amount, "what": what, "note": note, "unsure": unsure, "kind": kind}


DOGS = [
    {"name": "Toby", "zone": "Holiday Room", "departure": "2026-12-23", "note": "Slow feeder. Shares one raw food bag with Sheba, half each. Card: FR + F1 + F6.", "am": "fed",
     "items": [food("am", "FR", "1/2 bag", "raw food", unsure="Card gives no AM or PM, taken as morning."), food("am", "F1", "1 handful", "kibble")]},
    {"name": "Sophie", "zone": "Holiday Room", "departure": "2026-12-30", "am": "fed", "card_note": "Ate 2 1/2 cups this morning, read as one meal before the x2 rule.",
     "items": [food("am", "F1", "1 1/4 cups", "kibble", unsure=SPLIT), food("pm", "F1", "1 1/4 cups", "kibble", unsure=SPLIT)]},
    {"name": "Oakley", "zone": "Holiday Room", "departure": "2026-12-23", "am": "fed",
     "items": [food("am", "F4", "1 cup", "kibble", unsure=SPLIT), food("pm", "F4", "1 cup", "kibble", unsure=SPLIT)]},
    {"name": "Ozzy", "zone": "Holiday Room", "departure": "2027-01-04", "flags": ["lavender"], "am": "fed",
     "items": [food("am", "F5", "1 cup", "kibble", note="1 cup a day, all in the morning.")]},
    {"name": "Candy", "zone": "Holiday Room", "departure": "2026-12-22", "note": "Goes home today at 12:30 PM.", "am": "fed",
     "items": [food("am", "Under the desk", "2 cups", "kibble"), food("pm", "", "1 pill", "at night", kind="medicine")]},
    {"name": "Seven", "zone": "#3", "departure": "2026-12-23", "note": "Goes home Dec 23 at 4:45 PM.", "am": "fed",
     "items": [food("am", "FR", "1 patty", "raw, a full patty"), food("am", "FR", "1.5", "4CYTE, liquid. Mix it into the food bag with the meat.", kind="medicine"), food("pm", "FR", "1 patty", "raw, a full patty")]},
    {"name": "Maui", "zone": "#3", "departure": "2026-12-22", "note": "Goes home today at 5:00 PM.", "am": "fed",
     "items": [food("am", "F5", "1 cup", "kibble"), food("pm", "F5", "1 cup", "kibble")]},
    {"name": "Naasa", "zone": "#5", "departure": "2027-01-04", "am": "fed",
     "items": [food("am", "FR", "1 patty", "a full patty"), food("pm", "FR", "1 patty", "a full patty")]},
    {"name": "Xora", "zone": "#5", "departure": "2027-01-04", "note": "Escape artist.", "am": "fed",
     "items": [food("am", "FR", "1 patty", "a full patty"), food("pm", "FR", "1 patty", "a full patty")]},
    {"name": "Sascha", "zone": "#5", "departure": "2026-12-23", "flags": ["lavender"], "note": "Goes home Dec 23 at 4 PM.", "am": "fed",
     "items": [food("am", "F5", "1/2", "kibble"), food("pm", "FR", "1 can", "")]},
    {"name": "Winnie", "zone": "#5", "departure": "2026-12-23", "flags": ["lavender"], "note": "Goes home Dec 23 at 4 PM.", "am": "fed",
     "items": [food("am", "F5", "1/2", "kibble"), food("pm", "FR", "1 can", "")]},
    {"name": "Biscuit", "zone": "#5", "departure": "2027-01-04", "am": "fed",
     "items": [food("am", "F1", "1/2 cup", "big can on the floor", unsure=SPLIT), food("pm", "F1", "1/2 cup", "big can on the floor", unsure=SPLIT)]},
    {"name": "Sheba", "zone": "#5-1", "departure": "2026-12-23", "flags": ["orange", "green"], "note": "Shares one raw food bag with Toby, half each. Card: FR + F1 + F6, with a food note on F6 (first word unreadable).", "am": "ready",
     "items": [food("am", "FR", "1/2 bag", "raw food"), food("pm", "FR", "1/2 bag", "raw food")]},
    {"name": "Bailey", "zone": "Husky Yard", "departure": "2027-01-04", "am": "fed",
     "items": [food("am", "F2", "3/4 cup", "kibble", unsure=SPLIT), food("pm", "F2", "3/4 cup", "kibble", unsure=SPLIT)]},
    {"name": "Bru", "zone": "Husky Yard", "note": "Big husky. Low carb.", "am": "fed",
     "items": [food("am", "F2", "3/4 cup", "low carb kibble", unsure=SPLIT), food("pm", "F2", "3/4 cup", "low carb kibble", unsure=SPLIT)]},
    {"name": "Sona", "zone": "Husky Yard", "note": "Small husky. Low carb.", "am": "fed",
     "items": [food("am", "F2", "1/2 cup", "low carb kibble", unsure=SPLIT), food("pm", "F2", "1/2 cup", "low carb kibble", unsure=SPLIT)]},
    {"name": "Dioji", "zone": "Husky Yard", "note": "Eats together with Russell.", "am": "fed",
     "items": [food("am", "F3", "1 cup", "kibble", unsure=SPLIT), food("pm", "F3", "1 cup", "kibble", unsure=SPLIT)]},
    {"name": "Russell", "zone": "Husky Yard", "note": "Eats together with Dioji. Card has an unreadable note at the bottom.", "am": "fed",
     "items": [food("am", "F3", "1 cup", "kibble", unsure=SPLIT), food("pm", "F3", "1 cup", "kibble", unsure=SPLIT)]},
    {"name": "Rudy", "zone": "#2",
     "items": [food("am", "F1", "half of 3/4 cup", "kibble", unsure="Card says 3/4 x2: 3/4 cup each meal or 3/4 for the day? Confirm with Lisa."), food("pm", "F1", "half of 3/4 cup", "kibble", unsure="Card says 3/4 x2: 3/4 cup each meal or 3/4 for the day? Confirm with Lisa.")]},
    {"name": "Kirby", "zone": "#2", "departure": "2026-12-30",
     "items": [food("am", "F1", "1 portion", "dry food"), food("pm", "F1", "1 can", "")]},
    {"name": "Bamba", "zone": "#2", "departure": "2027-01-02",
     "items": [food("am", "F6", "1 patty", "raw"), food("am", "F2", "1", "vitamin", kind="extra"), food("pm", "F6", "1 patty", "raw")]},
    {"name": "Abbey", "zone": "#2", "departure": "2026-12-31", "flags": ["pink"], "eats_last": True, "note": "Pill first, then food an hour later. Feed her last.", "card_note": "Pill given at 8:00 AM.",
     "items": [food("am", "", "1", "pill, before anything else", kind="medicine"), food("am", "F4", "1/4 cup", "dry food + 1 slice of wet food", unsure="Card gives no AM or PM.")]},
    {"name": "Squid", "zone": "#2", "departure": "2026-12-24", "flags": ["pink"], "note": "Didn't finish eating last night.",
     "items": [food("pm", "F3", "3/4 cup", "kibble", note="3/4 cup a day, at night.")]},
    {"name": "Roo", "zone": "#2", "departure": "2026-12-24", "flags": ["pink"], "note": "Training the pet door.",
     "items": [food("pm", "F3", "2 1/2 cups", "kibble", note="2.5 cups a day, at night.")]},
    {"name": "Neo", "zone": "Upstairs", "departure": "2027-01-19", "note": "Cat. No feeding notes on the card.", "items": []},
    {"name": "Louie", "zone": "", "arrival": "2026-12-22", "note": "Arrived today.",
     "items": [food("pm", "F4", "3 cups", "kibble", note="3 cups a day, in the evening.")]},
    {"name": "Coconut", "zone": "Daycare", "arrival": "2026-12-22", "note": "New. Daycare only, comes in the evening.", "items": []},
    {"name": "Hank", "zone": "Daycare", "arrival": "2026-12-22", "note": "Daycare, today only.", "items": []},
]


def seed(engine):
    with engine.begin() as conn:
        done = core.rows(conn, "SELECT value FROM app_settings WHERE name = :name", name=SEED_KEY)
        if done and done[0]["value"] == SEED_VERSION:
            return
        core.set_zones(conn, ZONES)
        for entry in DOGS:
            try:
                dog_id = core.find_dog(conn, entry["name"])
            except ValueError as error:
                if "More than one" in str(error):
                    dog_id = core.rows(conn, "SELECT id FROM dogs WHERE lower(name) = :name AND present ORDER BY id DESC LIMIT 1", name=entry["name"].lower())[0]["id"]
                else:
                    dog_id = core.add_dog(conn, entry["name"], arrival=entry.get("arrival", ""))
            current = core.rows(conn, "SELECT departure, arrival FROM dogs WHERE id = :id", id=dog_id)[0]
            core.update_dog(
                conn, dog_id,
                zone=entry.get("zone", ""),
                flags=entry.get("flags", []),
                departure=entry.get("departure") if entry.get("departure") and not current["departure"] else None,
                feed_note=entry.get("note", ""),
                eats_last=entry.get("eats_last", False),
                checked_in=True,
            )
            if not core.sheet(conn, dog_id):
                core.set_sheet(conn, dog_id, entry["items"])
            if entry.get("am"):
                core.set_status(conn, DAY, "am", [dog_id], entry["am"], "Arturo")
            if entry.get("card_note"):
                core.set_card_note(conn, DAY, "am", dog_id, entry["card_note"], "Arturo")
        conn.execute(text("UPDATE board_cards SET restocked = true WHERE day = :day AND meal = 'am'"), {"day": DAY})
        conn.execute(text("DELETE FROM app_settings WHERE name = :name"), {"name": SEED_KEY})
        conn.execute(text("INSERT INTO app_settings (name, value) VALUES (:name, :value)"), {"name": SEED_KEY, "value": SEED_VERSION})


TIMES_KEY = "board_times"
TIMES_VERSION = "2026-12-23"
TIMES = {
    "Candy": (None, "12:30 PM"), "Maui": (None, "5:00 PM"), "Seven": (None, "4:45 PM"), "Sascha": (None, "4:00 PM"), "Winnie": (None, "4:00 PM"),
    "Toby": (None, "12:45 PM"), "Sheba": (None, "12:45 PM"), "Oakley": ("8:00 AM", "8:15 AM"), "Bailey": (None, "5:00 PM"), "Neo": (None, "12:45 PM"),
    "Bamba": (None, "10:00 AM"), "Kirby": ("12:45 PM", "12:30 PM"), "Abbey": ("8:15 AM", "8:15 AM"), "Squid": ("12:45 PM", "12:45 PM"), "Roo": ("12:45 PM", "12:45 PM"),
    "Sophie": ("12:00 PM", "8:15 AM"), "Ozzy": ("10:00 AM", "10:00 AM"), "Bella Boops": ("7:15 AM", "5:45 PM"), "Piper Luna": ("7:30 AM", "5:00 PM"),
}


def seed_times(engine):
    with engine.begin() as conn:
        done = core.rows(conn, "SELECT value FROM app_settings WHERE name = :name", name=TIMES_KEY)
        if done and done[0]["value"] == TIMES_VERSION:
            return
        for name, (arrives, leaves) in TIMES.items():
            try:
                dog_id = core.find_dog(conn, name)
            except ValueError:
                continue
            current = core.rows(conn, "SELECT arrival_time, departure_time FROM dogs WHERE id = :id", id=dog_id)[0]
            core.update_dog(conn, dog_id, arrival_time=arrives if arrives and not current["arrival_time"] else None, departure_time=leaves if leaves and not current["departure_time"] else None)
        conn.execute(text("DELETE FROM app_settings WHERE name = :name"), {"name": TIMES_KEY})
        conn.execute(text("INSERT INTO app_settings (name, value) VALUES (:name, :value)"), {"name": TIMES_KEY, "value": TIMES_VERSION})


ZONES_KEY = "zones_merged"


def merge_zones(engine):
    with engine.begin() as conn:
        if core.rows(conn, "SELECT 1 FROM app_settings WHERE name = :name", name=ZONES_KEY):
            return
        sections = [row["name"] for row in core.rows(conn, "SELECT name FROM sections ORDER BY position, id")]
        for name in sections:
            short = "#" + name[len("Section "):].strip() if name.startswith("Section ") else None
            if short and short not in sections:
                conn.execute(text("UPDATE sections SET name = :short WHERE name = :name"), {"short": short, "name": name})
                conn.execute(text("UPDATE dogs SET section = :short WHERE section = :name"), {"short": short, "name": name})
                conn.execute(text("UPDATE board_tasks SET zone = :short WHERE zone = :name"), {"short": short, "name": name})
        zones = [row["name"] for row in core.rows(conn, "SELECT name FROM board_zones ORDER BY position, id")]
        rest = [row["name"] for row in core.rows(conn, "SELECT name FROM sections ORDER BY position, id") if row["name"] not in zones]
        for position, name in enumerate(zones + rest, start=1):
            if core.rows(conn, "SELECT 1 FROM sections WHERE name = :name", name=name):
                conn.execute(text("UPDATE sections SET position = :position WHERE name = :name"), {"name": name, "position": position})
            else:
                conn.execute(text("INSERT INTO sections (name, position) VALUES (:name, :position)"), {"name": name, "position": position})
        conn.execute(text("UPDATE dogs SET section = board_zone WHERE board_zone != ''"))
        conn.execute(text("INSERT INTO app_settings (name, value) VALUES (:name, :value)"), {"name": ZONES_KEY, "value": "2026-12-23"})


BOARD_ONLY_KEY = "zones_board_only"


def board_spots_only(engine):
    with engine.begin() as conn:
        if core.rows(conn, "SELECT 1 FROM app_settings WHERE name = :name", name=BOARD_ONLY_KEY):
            return
        conn.execute(text("""UPDATE dogs SET section = '' WHERE board_zone = '' AND section != ''
            AND id NOT IN (SELECT dog_id FROM board_changes WHERE dog_id IS NOT NULL AND what LIKE 'Spot:%')"""))
        conn.execute(text("""DELETE FROM sections WHERE name NOT IN (SELECT name FROM board_zones)
            AND name NOT IN (SELECT section FROM dogs) AND name NOT IN (SELECT zone FROM board_tasks)"""))
        conn.execute(text("INSERT INTO app_settings (name, value) VALUES (:name, :value)"), {"name": BOARD_ONLY_KEY, "value": "2026-12-23"})


ILSA_KEY = "rename_elsa_ilsa"


def rename_ilsa(engine):
    with engine.begin() as conn:
        if core.rows(conn, "SELECT 1 FROM app_settings WHERE name = :name", name=ILSA_KEY):
            return
        if conn.execute(text("UPDATE dogs SET name = 'Ilsa' WHERE id = 37 AND name = 'Elsa'")).rowcount:
            core.record_change(conn, "Arturo", "feeding", "Name: Elsa → Ilsa", "Ilsa", 37, 37)
        conn.execute(text("INSERT INTO app_settings (name, value) VALUES (:name, :value)"), {"name": ILSA_KEY, "value": "2026-12-25"})
