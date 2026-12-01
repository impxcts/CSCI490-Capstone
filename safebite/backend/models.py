"""
models.py - The database tables.

    users     -> accounts (email + hashed password)
    scans     -> every barcode someone scanned
    triggers  -> the ingredients each user wants to avoid
    products  -> product info we got from Open Food Facts

Each class is a table. Change one? Make a migration too (see migrations/).

Security: passwords are only ever stored hashed, to_dict() never sends the
hash, and the database has its own CHECK rules on top of these columns
(migration 0004), so it refuses bad data even if a bug lets it through.
"""

from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

database = SQLAlchemy()


def get_current_utc_time():
    """UTC now (the phone shows local time)."""
    return datetime.now(timezone.utc)


def format_timestamp_as_iso(timestamp):
    """Like "2026-10-09T20:15:00+00:00". SQLite drops the time zone, so add UTC back."""
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.isoformat()


class User(database.Model):
    """One account."""

    __tablename__ = "users"

    id = database.Column(database.Integer, primary_key=True)

    # unique, lowercase (database rule), max 254 characters
    email = database.Column(database.String(255), unique=True, nullable=False, index=True)

    # a salted PBKDF2 hash. The real password is never stored anywhere
    password_hash = database.Column(database.String(255), nullable=False)

    created_at = database.Column(
        database.DateTime(timezone=True), default=get_current_utc_time, nullable=False
    )

    # user.scans; deleting a user deletes their scans too
    scans = database.relationship(
        "Scan", backref="user", lazy=True, cascade="all, delete-orphan"
    )

    def set_password(self, plain_text_password):
        # pbkdf2, not the default scrypt, which crashes on macOS's Python 3.9
        self.password_hash = generate_password_hash(plain_text_password, method="pbkdf2:sha256")

    def check_password(self, plain_text_password):
        return check_password_hash(self.password_hash, plain_text_password)

    def to_dict(self):
        """What the app gets. No password hash, ever."""
        return {
            "id": self.id,
            "email": self.email,
            "created_at": format_timestamp_as_iso(self.created_at),
        }


class Scan(database.Model):
    """One barcode someone scanned."""

    __tablename__ = "scans"

    id = database.Column(database.Integer, primary_key=True)

    user_id = database.Column(
        database.Integer, database.ForeignKey("users.id"), nullable=False, index=True
    )

    # text, since barcodes can start with 0. Database rule: 6-14 digits only
    barcode = database.Column(database.String(128), nullable=False)

    barcode_type = database.Column(database.String(32), nullable=True)

    scanned_at = database.Column(
        database.DateTime(timezone=True), default=get_current_utc_time, nullable=False
    )

    def to_dict(self):
        return {
            "id": self.id,
            "barcode": self.barcode,
            "barcode_type": self.barcode_type,
            "scanned_at": format_timestamp_as_iso(self.scanned_at),
        }


class Trigger(database.Model):
    """Something a user avoids: a preset like "milk" or their own like "garlic"."""

    __tablename__ = "triggers"

    # no duplicates per user
    __table_args__ = (
        database.UniqueConstraint("user_id", "name", name="unique_trigger_per_user"),
    )

    id = database.Column(database.Integer, primary_key=True)

    user_id = database.Column(
        database.Integer, database.ForeignKey("users.id"), nullable=False, index=True
    )

    # lowercase, 2-60 characters (database rule)
    name = database.Column(database.String(60), nullable=False)

    created_at = database.Column(
        database.DateTime(timezone=True), default=get_current_utc_time, nullable=False
    )


class Product(database.Model):
    """Open Food Facts info, saved so each product is only looked up once."""

    __tablename__ = "products"

    # 6-14 digits (database rule)
    barcode = database.Column(database.String(128), primary_key=True)

    # False if Open Food Facts didn't have it
    was_found = database.Column(database.Boolean, nullable=False, default=False)

    name = database.Column(database.String(300), nullable=True)
    brand = database.Column(database.String(300), nullable=True)

    ingredients_text = database.Column(database.Text, nullable=True)

    # non-English lists get a Caution, since we only know English ingredient names
    ingredients_in_english = database.Column(database.Boolean, nullable=False, default=True)

    # allergens like ["en:milk"] and "may contain" warnings like ["en:peanuts"]
    allergen_tags = database.Column(database.JSON, nullable=False, default=list)
    may_contain_tags = database.Column(database.JSON, nullable=False, default=list)

    # https links only (checked in food_lookup.py)
    image_url = database.Column(database.String(500), nullable=True)

    # general to specific, like ["Spreads", "Chocolate spreads"] (for safer swaps).
    # None = looked up before we saved categories
    category_names = database.Column(database.JSON, nullable=True)

    fetched_at = database.Column(
        database.DateTime(timezone=True), default=get_current_utc_time, nullable=False
    )

    def to_dict(self):
        return {
            "barcode": self.barcode,
            "was_found": self.was_found,
            "name": self.name,
            "brand": self.brand,
            "ingredients_text": self.ingredients_text,
            "image_url": self.image_url,
        }
