from types import SimpleNamespace
import os
from datetime import date, datetime, time as dt_time

from sqlalchemy import ARRAY, Boolean, Integer, Date, DateTime, Float, ForeignKey, LargeBinary, SmallInteger, String, Text, Time, UniqueConstraint, create_engine, false, func, true
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./happytails.db").replace("postgres://", "postgresql://", 1)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Person(Base):
    __tablename__ = "people"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    role: Mapped[str] = mapped_column(String(20), default="staff")
    pin_hash: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200), default="", server_default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    failed_attempts: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    faces_on: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    faces_on_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    refs: Mapped[list["PersonRef"]] = relationship(cascade="all, delete-orphan")


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role: Mapped[str] = mapped_column(String(20), primary_key=True)
    action: Mapped[str] = mapped_column(String(40), primary_key=True)
    allowed: Mapped[bool] = mapped_column(Boolean, default=True)


class Visit(Base):
    __tablename__ = "dog_visits"

    id: Mapped[int] = mapped_column(primary_key=True)
    dog_id: Mapped[int] = mapped_column(ForeignKey("dogs.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(20))
    person: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Section(Base):
    __tablename__ = "sections"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    position: Mapped[int] = mapped_column(default=0)


class Dog(Base):
    __tablename__ = "dogs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    section: Mapped[str] = mapped_column(String(80), default="", server_default="")
    size: Mapped[str] = mapped_column(String(20), default="", server_default="")
    arrival: Mapped[date | None] = mapped_column(Date)
    departure: Mapped[date | None] = mapped_column(Date)
    owner_name: Mapped[str] = mapped_column(String(160), default="", server_default="")
    owner_phone: Mapped[str] = mapped_column(String(40), default="", server_default="")
    owner_email: Mapped[str] = mapped_column(String(200), default="", server_default="")
    notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    share_token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    cover_photo_id: Mapped[int | None]
    cover_key: Mapped[str] = mapped_column(String(300), default="", server_default="")
    cover_crop: Mapped[str] = mapped_column(String(80), default="", server_default="")
    present: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    board_zone: Mapped[str] = mapped_column(String(80), default="", server_default="")
    arrival_time: Mapped[dt_time | None] = mapped_column(Time)
    arrival_spot: Mapped[str] = mapped_column(String(80), default="", server_default="")
    departure_time: Mapped[dt_time | None] = mapped_column(Time)
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flags: Mapped[str] = mapped_column(String(80), default="", server_default="")
    feed_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    eats_last: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    photos: Mapped[list["Photo"]] = relationship(back_populates="dog", cascade="all, delete-orphan", primaryjoin="and_(Dog.id == Photo.dog_id, Photo.archived_at.is_(None), Photo.quality_hidden_at.is_(None))", order_by=lambda: (func.coalesce(Photo.taken_at, Photo.created_at).desc(), Photo.id.desc()))
    visits: Mapped[list["Visit"]] = relationship(cascade="all, delete-orphan", order_by=lambda: Visit.id.desc())

    @property
    def cover(self):
        photo = next((photo for photo in self.photos if photo.id == self.cover_photo_id), self.photos[-1] if self.photos else None)
        if photo and self.cover_key and photo.id == self.cover_photo_id and self.cover_crop.startswith(f"{photo.id},"):
            return SimpleNamespace(id=photo.id, thumb_key=self.cover_key, web_key=photo.web_key, original_key=photo.original_key, filename=photo.filename, width=720, height=720)
        return photo


class Photo(Base):
    __tablename__ = "dog_photos"

    id: Mapped[int] = mapped_column(primary_key=True)
    dog_id: Mapped[int] = mapped_column(ForeignKey("dogs.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    original_key: Mapped[str] = mapped_column(String(300))
    web_key: Mapped[str] = mapped_column(String(300))
    thumb_key: Mapped[str] = mapped_column(String(300))
    width: Mapped[int]
    height: Mapped[int]
    size_bytes: Mapped[int]
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    camera_taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id", ondelete="SET NULL"), index=True)
    indexed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    people: Mapped[int | None] = mapped_column(SmallInteger)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    liked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    public: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    quality_hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quality_reason: Mapped[str] = mapped_column(String(20), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    dog: Mapped[Dog] = relationship(back_populates="photos")

    @property
    def when(self):
        return self.taken_at or self.created_at


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    original_key: Mapped[str] = mapped_column(String(300))
    web_key: Mapped[str] = mapped_column(String(300))
    thumb_key: Mapped[str] = mapped_column(String(300))
    width: Mapped[int]
    height: Mapped[int]
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    camera_taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    people: Mapped[int | None] = mapped_column(SmallInteger)
    people_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sharpness: Mapped[float | None] = mapped_column(Float)
    appeal: Mapped[float | None] = mapped_column(Float)
    clip_scores: Mapped[str | None] = mapped_column(Text)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    archive_reason: Mapped[str] = mapped_column(String(20), default="", server_default="")
    keep_id: Mapped[int | None] = mapped_column()
    liked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    public: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    old_import: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    background: Mapped[bool | None] = mapped_column(Boolean, index=True)
    background_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    photo_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fixed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fix_detail: Mapped[str] = mapped_column(Text, default="", server_default="")
    plain_web_key: Mapped[str] = mapped_column(String(300), default="", server_default="")
    plain_thumb_key: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    faces: Mapped[list["Face"]] = relationship(back_populates="upload", cascade="all, delete-orphan")

    @property
    def when(self):
        return self.taken_at or self.created_at


class UploadEvent(Base):
    __tablename__ = "upload_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch: Mapped[str] = mapped_column(String(80), default="", server_default="", index=True)
    upload_id: Mapped[int | None] = mapped_column(index=True)
    filename: Mapped[str] = mapped_column(String(255), default="", server_default="")
    event: Mapped[str] = mapped_column(String(30))
    detail: Mapped[str] = mapped_column(Text, default="", server_default="")
    person: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Face(Base):
    __tablename__ = "faces"

    id: Mapped[int] = mapped_column(primary_key=True)
    upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id", ondelete="CASCADE"), index=True)
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("dog_photos.id", ondelete="CASCADE"), index=True)
    dog_id: Mapped[int | None] = mapped_column(ForeignKey("dogs.id", ondelete="SET NULL"), index=True)
    group_key: Mapped[int | None] = mapped_column(index=True)
    score: Mapped[float] = mapped_column(Float, default=0)
    predicted_dog_id: Mapped[int | None] = mapped_column(ForeignKey("dogs.id", ondelete="SET NULL"))
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    not_dogs: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list, server_default="{}")
    candidates: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list, server_default="{}")
    review: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    excluded: Mapped[str] = mapped_column(String(20), default="", server_default="")
    reference: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    skip_reference: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    box: Mapped[list[float] | None] = mapped_column(ARRAY(Float))
    vector: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    upload: Mapped[Upload | None] = relationship(back_populates="faces")


class RecognizerSetting(Base):
    __tablename__ = "recognizer_settings"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[float]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Album(Base):
    __tablename__ = "albums"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    share_token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    reveal_until: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    items: Mapped[list["AlbumItem"]] = relationship(back_populates="album", cascade="all, delete-orphan", order_by=lambda: (AlbumItem.position, AlbumItem.id))

    @property
    def cover(self):
        return self.items[0].image if self.items else None


class AlbumItem(Base):
    __tablename__ = "album_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), index=True)
    upload_id: Mapped[int | None] = mapped_column(ForeignKey("uploads.id", ondelete="CASCADE"), index=True)
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("dog_photos.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(default=0)
    added_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    album: Mapped[Album] = relationship(back_populates="items")
    upload: Mapped[Upload | None] = relationship()
    photo: Mapped[Photo | None] = relationship()

    @property
    def image(self):
        return self.upload or self.photo


class AppSetting(Base):
    __tablename__ = "app_settings"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Invite(Base):
    __tablename__ = "invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[str] = mapped_column(String(120), default="", server_default="")



class PersonRef(Base):
    __tablename__ = "person_refs"

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id", ondelete="CASCADE"), index=True)
    image_key: Mapped[str] = mapped_column(String(300))
    vector: Mapped[bytes | None] = mapped_column(LargeBinary)
    found: Mapped[bool | None] = mapped_column(Boolean)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PersonPhoto(Base):
    __tablename__ = "person_photos"
    __table_args__ = (UniqueConstraint("person_id", "upload_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id", ondelete="CASCADE"), index=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("uploads.id", ondelete="CASCADE"), index=True)
    score: Mapped[float] = mapped_column(Float, default=0)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    method: Mapped[str] = mapped_column(String(10), default="face", server_default="face")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    upload: Mapped[Upload] = relationship()


class SyncDevice(Base):
    __tablename__ = "sync_devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    mode: Mapped[str] = mapped_column(String(10), default="keep")
    photos: Mapped[int] = mapped_column(default=0)
    failed: Mapped[int] = mapped_column(default=0)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DogMerge(Base):
    __tablename__ = "dog_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int]
    target_id: Mapped[int] = mapped_column(index=True)
    source_name: Mapped[str] = mapped_column(String(120))
    snapshot: Mapped[str] = mapped_column(Text)
    photo_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    face_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    predicted_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    visit_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    shared_uploads: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LookAlike(Base):
    __tablename__ = "look_alikes"
    __table_args__ = (UniqueConstraint("dog_a", "dog_b"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    dog_a: Mapped[int] = mapped_column(ForeignKey("dogs.id", ondelete="CASCADE"), index=True)
    dog_b: Mapped[int] = mapped_column(ForeignKey("dogs.id", ondelete="CASCADE"), index=True)
    added_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChangeSet(Base):
    __tablename__ = "change_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(120), default="", server_default="")
    source: Mapped[str] = mapped_column(String(20), default="person", server_default="person")
    kind: Mapped[str] = mapped_column(String(30), default="", server_default="")
    title: Mapped[str] = mapped_column(String(200))
    count: Mapped[int] = mapped_column(default=0, server_default="0")
    steps: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    items: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    snapshot: Mapped[str] = mapped_column(String(60), default="", server_default="")
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reverted_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PhotoDecision(Base):
    __tablename__ = "photo_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("uploads.id", ondelete="CASCADE"), index=True)
    decision: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(40), default="content_studio")
    decided_by: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    appeal: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FeedItem(Base):
    __tablename__ = "feed_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    dog_id: Mapped[int] = mapped_column(ForeignKey("dogs.id", ondelete="CASCADE"), index=True)
    meal: Mapped[str] = mapped_column(String(2))
    kind: Mapped[str] = mapped_column(String(12), default="food", server_default="food")
    spot: Mapped[str] = mapped_column(String(40), default="", server_default="")
    amount: Mapped[str] = mapped_column(String(120), default="", server_default="")
    what: Mapped[str] = mapped_column(String(160), default="", server_default="")
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    unsure: Mapped[str] = mapped_column(String(240), default="", server_default="")
    position: Mapped[int] = mapped_column(default=0, server_default="0")


class BoardZone(Base):
    __tablename__ = "board_zones"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    position: Mapped[int] = mapped_column(default=0)


class BoardCard(Base):
    __tablename__ = "board_cards"
    __table_args__ = (UniqueConstraint("day", "meal", "dog_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    meal: Mapped[str] = mapped_column(String(2))
    dog_id: Mapped[int] = mapped_column(ForeignKey("dogs.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(10), default="pending")
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    restocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    updated_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BoardTask(Base):
    __tablename__ = "board_tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    column: Mapped[str] = mapped_column(String(10), default="todo", server_default="todo", index=True)
    color: Mapped[str] = mapped_column(String(12), default="", server_default="")
    dog_id: Mapped[int | None] = mapped_column(ForeignKey("dogs.id", ondelete="SET NULL"))
    zone: Mapped[str] = mapped_column(String(80), default="", server_default="")
    due: Mapped[date | None] = mapped_column(Date)
    position: Mapped[int] = mapped_column(default=0, server_default="0")
    created_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    assignee: Mapped[str] = mapped_column(String(120), default="", server_default="")
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    planned_at: Mapped[dt_time | None] = mapped_column(Time)
    repeat: Mapped[str] = mapped_column(String(4), default="", server_default="")
    round_day: Mapped[date | None] = mapped_column(Date)
    round_meal: Mapped[str | None] = mapped_column(String(2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShiftPerson(Base):
    __tablename__ = "shift_people"
    __table_args__ = (UniqueConstraint("day", "shift", "person"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    shift: Mapped[str] = mapped_column(String(40))
    person: Mapped[str] = mapped_column(String(120))
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MoveNote(Base):
    __tablename__ = "move_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    dog_id: Mapped[int] = mapped_column(ForeignKey("dogs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="any", server_default="any")
    text: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BoardTaskDone(Base):
    __tablename__ = "board_task_done"
    __table_args__ = (UniqueConstraint("task_id", "done_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(Integer, index=True)
    title: Mapped[str] = mapped_column(String(200))
    assignee: Mapped[str] = mapped_column(String(120), default="", server_default="")
    done_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class BoardChange(Base):
    __tablename__ = "board_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    by_name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    area: Mapped[str] = mapped_column(String(12))
    what: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(String(10), default="", server_default="")
    target_id: Mapped[int | None] = mapped_column(Integer)
    dog_id: Mapped[int | None] = mapped_column(Integer)
    routine: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class BoardChangeSeen(Base):
    __tablename__ = "board_change_seen"
    __table_args__ = (UniqueConstraint("change_id", "viewer"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    change_id: Mapped[int] = mapped_column(ForeignKey("board_changes.id", ondelete="CASCADE"), index=True)
    viewer: Mapped[str] = mapped_column(String(120))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AssistantUse(Base):
    __tablename__ = "assistant_uses"
    __table_args__ = (UniqueConstraint("day", "person"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    person: Mapped[str] = mapped_column(String(120))
    orders: Mapped[int] = mapped_column(default=0, server_default="0")
    input_tokens: Mapped[int] = mapped_column(default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(default=0, server_default="0")
