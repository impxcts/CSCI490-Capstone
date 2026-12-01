"""
security.py - SafeBite's security rules in one place.

    input rules      what a valid barcode, email, and password look like
    RateLimiter      slows down password guessing and spam sign-ups
    headers          safe defaults added to every response
    secret key check refuses to start with a weak or missing key

SQL injection is handled by how we query (SQLAlchemy keeps input separate
from SQL), not in here. See the note in app.py and SECURITY.md.
"""

import re
import threading
import time
from collections import defaultdict, deque

# ----- input rules -----

# 6-14 digits. [0-9] not \d, since \d also matches digits like "٣" or "３"
BARCODE_PATTERN = re.compile(r"^[0-9]{6,14}$")
BARCODE_TYPE_PATTERN = re.compile(r"^[a-z0-9_]{1,32}$")  # like "ean13"
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")  # name@something.com
MAX_EMAIL_LENGTH = 254

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128  # giant passwords are slow to hash (could be used to slow us down)

# the first passwords any guessing program tries
COMMON_PASSWORDS = {
    "password", "password1", "password12", "password123", "passw0rd", "p@ssw0rd",
    "12345678", "123456789", "1234567890", "11111111", "00000000", "87654321",
    "qwerty123", "qwertyuiop", "1q2w3e4r", "1qaz2wsx", "abcd1234", "abc12345",
    "iloveyou", "sunshine", "princess", "football", "baseball", "superman",
    "trustno1", "letmein1", "welcome1", "admin123", "changeme", "safebite",
}


def is_valid_barcode(barcode):
    return isinstance(barcode, str) and bool(BARCODE_PATTERN.match(barcode))


def clean_barcode_type(barcode_type):
    """The barcode type if it looks normal, otherwise None (it's optional)."""
    if isinstance(barcode_type, str):
        barcode_type = barcode_type.strip().lower()
        if BARCODE_TYPE_PATTERN.match(barcode_type):
            return barcode_type
    return None


def is_valid_email(email):
    return len(email) <= MAX_EMAIL_LENGTH and bool(EMAIL_PATTERN.match(email))


def is_common_password(password):
    return password.lower() in COMMON_PASSWORDS


# ----- rate limiting -----

class RateLimiter:
    """Blocks a key (like an IP + email) after too many attempts in a time window.

    Counts live in memory, so they reset on restart. Fine for one server;
    with several you'd share them through something like Redis.
    """

    def __init__(self, max_attempts, window_seconds):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.attempts = defaultdict(deque)  # key -> times of recent attempts
        self.lock = threading.Lock()  # Flask handles requests in parallel

    def _forget_old_attempts(self, key, now):
        recent = self.attempts[key]
        while recent and now - recent[0] > self.window_seconds:
            recent.popleft()
        return recent

    def is_blocked(self, key):
        with self.lock:
            return len(self._forget_old_attempts(key, time.monotonic())) >= self.max_attempts

    def seconds_until_unblocked(self, key):
        """For the "try again in X minutes" message."""
        with self.lock:
            recent = self._forget_old_attempts(key, time.monotonic())
            if not recent:
                return 0
            return max(1, int(self.window_seconds - (time.monotonic() - recent[0])) + 1)

    def record_attempt(self, key):
        with self.lock:
            now = time.monotonic()
            self._forget_old_attempts(key, now).append(now)

    def reset(self, key):
        with self.lock:
            self.attempts.pop(key, None)


# ----- security headers -----

# the API only sends JSON, so these can be strict
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",  # don't guess file types
    "X-Frame-Options": "DENY",  # no embedding in other sites
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",  # load nothing
    "Referrer-Policy": "no-referrer",  # don't leak our URLs
    "Cache-Control": "no-store",  # responses have health info and tokens, don't save them
    # once it's on https, browsers stick to https (ignored over plain http)
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
}


def add_security_headers(response):
    for header_name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header_name, value)
    return response


# ----- secret key check -----

MIN_SECRET_KEY_LENGTH = 32

# placeholders from .env.example and older versions (public on GitHub, so never safe)
PLACEHOLDER_SECRET_KEYS = {
    "replace-me-with-a-long-random-string",
    "dev-only-secret-change-me-before-any-real-deployment",
}


def check_secret_key(secret_key):
    """The key signs login tokens. Anyone who knows it can log in as anyone."""
    if not secret_key or secret_key in PLACEHOLDER_SECRET_KEYS or len(secret_key) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            "JWT_SECRET_KEY in backend/.env is missing or too weak. Make a new one with:\n"
            '    python3 -c "import secrets; print(secrets.token_hex(32))"\n'
            "and paste it into .env as JWT_SECRET_KEY=..."
        )
