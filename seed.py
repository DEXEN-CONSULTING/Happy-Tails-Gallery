import os
import secrets
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select

from app.db import Dog, SessionLocal
from app.main import add_photo

SAMPLES_DIR = Path(__file__).parent / "samples"
TODAY = date.today()
SAMPLE_DOGS = [
    ("max", "Max", "Big field", "Large", -12, 9, "Ana (sample)", "+1 416 555 0101", "ana@example.com", "Loves the lake. Gets along with every big dog."),
    ("bella", "Bella", "Big field", "Medium", -5, 2, "Ben (sample)", "+1 416 555 0102", "ben@example.com", "Shy for the first hour, then very playful."),
    ("cooper", "Cooper", "Big field", "Large", -30, 60, "Carla (sample)", "+1 647 555 0103", "carla@example.com", "Long stay. Eats twice a day, no chicken."),
    ("charlie", "Charlie", "Little yard", "Small", -2, 5, "Dev (sample)", "+1 905 555 0104", "dev@example.com", "Barks at the gate. Best with small dogs."),
    ("luna", "Luna", "Little yard", "Small", -1, 14, "Eli (sample)", "+1 416 555 0105", "eli@example.com", "Needs a sweater outside."),
    ("milo", "Milo", "Little yard", "Medium", 0, 7, "Fran (sample)", "+1 647 555 0106", "fran@example.com", "Arrived today. Still getting to know the group."),
    ("daisy", "Daisy", "Quiet house", "Medium", -8, 3, "Gus (sample)", "+1 905 555 0107", "gus@example.com", "Older dog. Short walks, soft food."),
    ("rocky", "Rocky", "Quiet house", "Large", -3, 1, "Hana (sample)", "+1 416 555 0108", "hana@example.com", "Keep apart from Charlie at meal time."),
]

if os.getenv("SEED_SAMPLES", "").lower() == "true":
    with SessionLocal() as db:
        for folder, name, section, size, arrived, leaves, owner, phone, email, notes in SAMPLE_DOGS:
            if db.scalar(select(Dog).where(Dog.name == name)):
                continue
            dog = Dog(
                name=name,
                section=section,
                size=size,
                arrival=TODAY + timedelta(days=arrived),
                departure=TODAY + timedelta(days=leaves),
                owner_name=owner,
                owner_phone=phone,
                owner_email=email,
                notes=notes,
                share_token=secrets.token_urlsafe(16),
            )
            db.add(dog)
            db.commit()
            for path in sorted((SAMPLES_DIR / folder).glob("*.jpg")):
                add_photo(dog, path.read_bytes(), path.name, "image/jpeg", db)
        print("Sample dogs ready")
