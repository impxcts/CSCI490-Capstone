"""
test_security.py - Tries to break into SafeBite and checks that it doesn't work.

Run with:  pytest test_security.py -v

Each test acts like an attacker: SQL injection, password guessing, fake login
tokens, sneaky inputs. Every test should pass, which means every attack failed.
"""

import re
import time
from pathlib import Path

import jwt
import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

import app as app_module
import security
from app import create_app, prepare_database
from models import Scan, Trigger, User, database
from services import food_lookup, matching

TEST_SECRET_KEY = "test-secret-key-that-is-long-enough-for-hs256"
EMAIL = "sam@example.com"
PASSWORD = "goodpassword"

# classic SQL injection strings. If the code glued these into SQL, they'd
# turn "find this user" into "find every user" or "delete the table"
SQL_INJECTION_ATTEMPTS = [
    "' OR '1'='1",
    "' OR 1=1 --",
    "sam@example.com' --",
    "'; DROP TABLE users; --",
    "\" OR \"\"=\"",
    "' UNION SELECT id, email, password_hash FROM users --",
]


# ----- setup -----

@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    """Pretends every barcode isn't in Open Food Facts (these tests don't need real products)."""
    monkeypatch.setattr(food_lookup, "fetch_from_open_food_facts", lambda barcode: None)


@pytest.fixture
def flask_app(tmp_path):
    flask_app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
        "JWT_SECRET_KEY": TEST_SECRET_KEY,
    })
    prepare_database(flask_app)
    return flask_app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()


def sign_up(client, email=EMAIL, password=PASSWORD):
    return client.post("/api/register", json={"email": email, "password": password})


def log_in(client, email=EMAIL, password=PASSWORD):
    return client.post("/api/login", json={"email": email, "password": password})


def auth_header(token):
    return {"Authorization": f"Bearer {token}"}


def count_users(flask_app):
    with flask_app.app_context():
        return User.query.count()


def table_names(flask_app):
    with flask_app.app_context():
        return set(inspect(database.engine).get_table_names())


# ----- SQL injection -----

@pytest.mark.parametrize("attack", SQL_INJECTION_ATTEMPTS)
def test_sql_injection_as_the_email_does_not_log_you_in(client, flask_app, attack):
    sign_up(client)
    response = log_in(client, email=attack, password=attack)

    assert response.status_code == 401
    assert "token" not in response.get_json()
    # and nothing got deleted
    assert count_users(flask_app) == 1
    assert "users" in table_names(flask_app)


@pytest.mark.parametrize("attack", SQL_INJECTION_ATTEMPTS)
def test_sql_injection_as_the_password_does_not_log_you_in(client, attack):
    sign_up(client)
    response = log_in(client, password=attack)
    assert response.status_code == 401


def test_injection_text_gets_saved_as_plain_text_not_run(client, flask_app):
    # this is a valid-looking email that's also an attack. If it ran as SQL,
    # the users table would be gone. Instead it should just be a weird email.
    sneaky_email = "robert');drop_table_users;--@school.edu"
    response = sign_up(client, email=sneaky_email)

    assert response.status_code == 201
    assert "users" in table_names(flask_app)
    with flask_app.app_context():
        assert User.query.filter_by(email=sneaky_email).count() == 1
    # and you can log in with it, because it's just text
    assert log_in(client, email=sneaky_email).status_code == 200


def test_injection_in_trigger_names_is_saved_as_text_or_rejected(client, flask_app):
    token = sign_up(client).get_json()["token"]

    # quotes are allowed (for names like o'brien), and get saved exactly as typed
    saved = client.put(
        "/api/profile", json={"triggers": ["nut' or 'a"]}, headers=auth_header(token)
    )
    assert saved.status_code == 200
    assert saved.get_json()["triggers"] == ["nut' or 'a"]

    # semicolons, parentheses, and = aren't allowed at all
    for attack in ["milk'); DROP TABLE triggers; --", "x' or '1'='1"]:
        rejected = client.put(
            "/api/profile", json={"triggers": [attack]}, headers=auth_header(token)
        )
        assert rejected.status_code == 400
        # the error message doesn't repeat the attack back
        assert attack not in rejected.get_json()["error"]

    assert "triggers" in table_names(flask_app)


@pytest.mark.parametrize("attack", [
    "1 OR 1=1",
    "123456789012'; DROP TABLE scans; --",
    "123456789012 --",
    "../../../etc/passwd",
    "１２３４５６７８９０１２",  # "full-width" digits that look like numbers but aren't 0-9
])
def test_barcodes_that_arent_just_numbers_get_rejected(client, flask_app, attack):
    token = sign_up(client).get_json()["token"]
    response = client.post("/api/scans", json={"barcode": attack}, headers=auth_header(token))

    assert response.status_code == 400
    assert "scans" in table_names(flask_app)
    with flask_app.app_context():
        assert Scan.query.count() == 0


@pytest.mark.parametrize("attack_path", [
    "1%27%20OR%201%3D1",  # 1' OR 1=1
    "abc",
    "123",
])
def test_swaps_url_checks_the_barcode_too(client, attack_path):
    token = sign_up(client).get_json()["token"]
    client.put("/api/profile", json={"triggers": ["milk"]}, headers=auth_header(token))

    response = client.get(f"/api/products/{attack_path}/swaps", headers=auth_header(token))
    assert response.status_code == 400


def test_sending_objects_instead_of_text_doesnt_trick_login(client):
    # a trick from NoSQL databases: {"$ne": ""} means "anything that isn't empty"
    sign_up(client)
    response = client.post(
        "/api/login", json={"email": {"$ne": ""}, "password": {"$ne": ""}}
    )
    assert response.status_code == 401

    weird_signup = client.post("/api/register", json={"email": ["a@b.co"], "password": 12345678})
    assert weird_signup.status_code == 400


def test_app_code_never_builds_sql_out_of_text():
    """A tripwire: the app should only ever talk to the database through SQLAlchemy.

    If someone adds raw SQL like database.session.execute(text(f"... {email}"))
    later, this test fails so it gets looked at.
    """
    backend_folder = Path(__file__).parent
    app_files = [backend_folder / "app.py", backend_folder / "models.py", backend_folder / "security.py"]
    app_files += list((backend_folder / "services").glob("*.py"))

    raw_sql = re.compile(r"\btext\(|\.execute\(")  # SQLAlchemy's text( or .execute(
    for app_file in app_files:
        assert not raw_sql.search(app_file.read_text()), f"raw SQL in {app_file.name}"


# ----- password guessing -----

def test_too_many_wrong_passwords_locks_out_that_email(client):
    sign_up(client)
    for _ in range(app_module.MAX_FAILED_LOGINS):
        assert log_in(client, password="wrongpassword").status_code == 401

    # now even the right password has to wait
    blocked = log_in(client)
    assert blocked.status_code == 429
    assert "Too many tries" in blocked.get_json()["error"]

    # other accounts aren't affected
    sign_up(client, email="other@example.com")
    assert log_in(client, email="other@example.com").status_code == 200


def test_logging_in_successfully_resets_the_count(client):
    sign_up(client)
    for _ in range(app_module.MAX_FAILED_LOGINS - 1):
        log_in(client, password="wrongpassword")
    assert log_in(client).status_code == 200

    # starts over, so a few more mistakes are fine
    for _ in range(app_module.MAX_FAILED_LOGINS - 1):
        assert log_in(client, password="wrongpassword").status_code == 401
    assert log_in(client).status_code == 200


def test_too_many_signups_from_one_device_get_blocked(client):
    for number in range(app_module.MAX_SIGNUPS):
        assert sign_up(client, email=f"user{number}@example.com").status_code == 201
    assert sign_up(client, email="one-more@example.com").status_code == 429


def test_unknown_emails_still_do_a_password_check(client, monkeypatch):
    # if unknown emails skipped the slow password check, the fast answer would
    # tell an attacker "that email has no account"
    password_checks = []
    real_check = app_module.check_password_hash
    monkeypatch.setattr(
        app_module, "check_password_hash",
        lambda saved_hash, password: password_checks.append(1) or real_check(saved_hash, password),
    )
    log_in(client, email="nobody@example.com")
    assert len(password_checks) == 1


def test_super_long_passwords_get_rejected(client):
    response = sign_up(client, password="a" * 10_000)
    assert response.status_code == 400


def test_passwords_are_never_saved_as_plain_text(client, flask_app):
    sign_up(client)
    with flask_app.app_context():
        saved_hash = User.query.filter_by(email=EMAIL).one().password_hash
    assert PASSWORD not in saved_hash
    assert saved_hash.startswith("pbkdf2:sha256:")


# ----- fake login tokens -----

def test_token_signed_with_a_different_secret_is_rejected(client):
    sign_up(client)
    fake_token = jwt.encode(
        {"sub": "1", "type": "access", "exp": int(time.time()) + 3600},
        "a-secret-the-attacker-made-up-that-is-long-enough",
        algorithm="HS256",
    )
    response = client.get("/api/me", headers=auth_header(fake_token))
    assert response.status_code == 401


def test_unsigned_token_is_rejected(client):
    sign_up(client)
    # "alg": "none" means "trust me, no signature needed". Old libraries fell for this.
    unsigned_token = jwt.encode(
        {"sub": "1", "type": "access", "exp": int(time.time()) + 3600}, None, algorithm="none"
    )
    response = client.get("/api/me", headers=auth_header(unsigned_token))
    assert response.status_code == 401


def test_users_cant_see_each_others_profiles(client):
    alice_token = sign_up(client, email="alice@example.com").get_json()["token"]
    bob_token = sign_up(client, email="bob@example.com").get_json()["token"]
    client.put("/api/profile", json={"triggers": ["peanuts"]}, headers=auth_header(alice_token))

    bobs_profile = client.get("/api/profile", headers=auth_header(bob_token)).get_json()
    assert bobs_profile["triggers"] == []


@pytest.mark.parametrize("weak_key", [
    "",
    "short",
    "replace-me-with-a-long-random-string",  # the placeholder from .env.example
])
def test_server_wont_start_with_a_weak_secret_key(tmp_path, weak_key):
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        create_app({
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
            "JWT_SECRET_KEY": weak_key,
        })


# ----- server settings -----

def test_every_response_has_security_headers(client):
    for response in [client.get("/api/health"), client.get("/api/not-a-real-route")]:
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Cache-Control"] == "no-store"
        assert "default-src 'none'" in response.headers["Content-Security-Policy"]
        assert "max-age" in response.headers["Strict-Transport-Security"]


def test_huge_requests_get_turned_away(client):
    response = client.post("/api/login", json={"email": "a@b.co", "password": "x" * 100_000})
    assert response.status_code == 413
    assert "error" in response.get_json()


def test_crashes_dont_leak_details(client, monkeypatch):
    token = sign_up(client).get_json()["token"]

    def broken():
        raise ValueError("secret internal detail: /Users/someone/safebite/services/matching.py")

    monkeypatch.setattr(matching, "get_catalog_for_app", broken)
    response = client.get("/api/profile", headers=auth_header(token))

    assert response.status_code == 500
    body = response.get_data(as_text=True)
    assert "secret internal detail" not in body
    assert "Traceback" not in body
    assert response.get_json()["error"] == "Something went wrong on our end. Try again."


# ----- newer protections -----

@pytest.mark.parametrize("weak_password", ["password123", "12345678", "Qwerty123", "SafeBite"])
def test_common_passwords_get_rejected(client, weak_password):
    response = sign_up(client, password=weak_password)
    assert response.status_code == 400
    assert "too common" in response.get_json()["error"]


def test_trying_one_password_on_lots_of_emails_gets_blocked(client):
    # "password spraying": one guess each against many accounts, so the
    # per-account limit never kicks in. The per-device limit catches it.
    max_tries = app_module.LOGINS_PER_DEVICE[0]
    for number in range(max_tries):
        assert log_in(client, email=f"victim{number}@example.com").status_code == 401
    assert log_in(client, email="one-more@example.com").status_code == 429


@pytest.mark.filterwarnings("ignore:The HMAC key")  # the test key is short on purpose
def test_token_signed_a_different_way_is_rejected(client):
    # right secret, but HS512 instead of HS256. Only one signing method is allowed.
    sign_up(client)
    other_algorithm_token = jwt.encode(
        {"sub": "1", "type": "access", "exp": int(time.time()) + 3600},
        TEST_SECRET_KEY,
        algorithm="HS512",
    )
    response = client.get("/api/me", headers=auth_header(other_algorithm_token))
    assert response.status_code == 401


# ----- website cookie logins -----

def cookie_sign_up(client, email=EMAIL):
    return client.post("/api/register", json={"email": email, "password": PASSWORD, "use_cookie": True})


def login_cookie_header(response):
    return next(h for h in response.headers.getlist("Set-Cookie") if h.startswith("access_token_cookie="))


def test_website_login_uses_a_cookie_javascript_cant_read(client):
    response = cookie_sign_up(client)
    assert response.status_code == 201
    assert "token" not in response.get_json()  # nothing for a script to grab

    cookie = login_cookie_header(response)
    assert "HttpOnly" in cookie  # JavaScript can't read it
    assert "SameSite=Strict" in cookie  # other sites can't make the browser send it
    assert "Path=/api/" in cookie  # only goes to the API

    # and it works for logged-in routes
    assert client.get("/api/me").status_code == 200


def test_cookie_login_needs_the_csrf_token_to_change_anything(client):
    cookie_sign_up(client)

    # a forged request from another site would have the cookie but not the CSRF token
    forged = client.put("/api/profile", json={"triggers": ["milk"]})
    assert forged.status_code == 401

    csrf_token = client.get_cookie("csrf_access_token").value
    real = client.put("/api/profile", json={"triggers": ["milk"]}, headers={"X-CSRF-TOKEN": csrf_token})
    assert real.status_code == 200

    wrong = client.put("/api/profile", json={"triggers": ["eggs"]}, headers={"X-CSRF-TOKEN": "guess"})
    assert wrong.status_code == 401


def test_logout_deletes_the_cookie(client):
    cookie_sign_up(client)
    assert client.get("/api/me").status_code == 200

    client.post("/api/logout")
    assert client.get("/api/me").status_code == 401


def test_phone_app_logins_still_use_tokens(client):
    response = sign_up(client)
    assert "token" in response.get_json()
    assert not any(h.startswith("access_token_cookie=") for h in response.headers.getlist("Set-Cookie"))

# ----- deleting your account -----

def test_deleting_your_account_removes_all_your_data(client, flask_app):
    token = sign_up(client).get_json()["token"]
    client.put("/api/profile", json={"triggers": ["milk", "garlic"]}, headers=auth_header(token))
    client.post("/api/scans", json={"barcode": "012345678905"}, headers=auth_header(token))

    # someone else's data should be left alone
    other_token = sign_up(client, email="other@example.com").get_json()["token"]
    client.put("/api/profile", json={"triggers": ["eggs"]}, headers=auth_header(other_token))

    response = client.delete("/api/account", json={"password": PASSWORD}, headers=auth_header(token))
    assert response.status_code == 200

    with flask_app.app_context():
        assert User.query.filter_by(email=EMAIL).count() == 0
        assert Scan.query.count() == 0
        assert [t.name for t in Trigger.query.all()] == ["eggs"]

    # the old login doesn't work anymore, and the email can't log in
    assert client.get("/api/me", headers=auth_header(token)).status_code == 401
    assert log_in(client).status_code == 401


def test_deleting_needs_the_right_password(client, flask_app):
    token = sign_up(client).get_json()["token"]
    for wrong in ["wrongpassword", "", "' OR '1'='1"]:
        response = client.delete("/api/account", json={"password": wrong}, headers=auth_header(token))
        assert response.status_code == 403
    assert count_users(flask_app) == 1


def test_deleting_needs_a_login(client):
    assert client.delete("/api/account", json={"password": PASSWORD}).status_code == 401


def test_website_delete_needs_csrf_and_logs_you_out(client, flask_app):
    cookie_sign_up(client)
    # forged request: cookie but no CSRF token
    assert client.delete("/api/account", json={"password": PASSWORD}).status_code == 401
    assert count_users(flask_app) == 1

    csrf_token = client.get_cookie("csrf_access_token").value
    response = client.delete(
        "/api/account", json={"password": PASSWORD}, headers={"X-CSRF-TOKEN": csrf_token}
    )
    assert response.status_code == 200
    assert count_users(flask_app) == 0
    assert client.get("/api/me").status_code == 401

# ----- keeping secrets out of the code -----

PROJECT_FOLDER = Path(__file__).parent.parent

# things that look like real secrets (not placeholders)
SECRET_LOOKING_PATTERNS = {
    "database URL with a password": re.compile(r"postgres(ql)?://[^\s:/@]+:[^\s@]+@"),
    "hard-coded secret key": re.compile(r"""SECRET_KEY["'\]]*\s*[:=]\s*["'][^"'\s]{16,}["']"""),
    "GitHub token": re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    "OpenAI-style API key": re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    "AWS access key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def files_that_get_committed():
    """The app's code: backend (not tests), the phone app, and the web prototype if it's here."""
    backend = PROJECT_FOLDER / "backend"
    files = [path for path in backend.glob("*.py") if not path.name.startswith("test_")]
    files += list((backend / "services").glob("*.py"))
    files += list((backend / "migrations").rglob("*.py"))
    files += list((backend / "db").glob("*.sql"))
    for app_folder in ["mobile", "web"]:
        source = PROJECT_FOLDER / app_folder / "src"
        if source.exists():
            files += [path for path in source.rglob("*") if path.suffix in {".js", ".jsx"}]
        app_file = PROJECT_FOLDER / app_folder / "App.js"
        if app_file.exists():
            files.append(app_file)
    return files


def test_no_secrets_written_into_the_code():
    files = files_that_get_committed()
    assert len(files) > 5  # make sure we actually found the code
    for code_file in files:
        source = code_file.read_text(errors="ignore")
        for secret_kind, pattern in SECRET_LOOKING_PATTERNS.items():
            assert not pattern.search(source), f"{secret_kind} in {code_file.relative_to(PROJECT_FOLDER)}"


def test_env_files_are_kept_off_github():
    ignored = (PROJECT_FOLDER / ".gitignore").read_text().splitlines()
    assert ".env" in ignored


def test_env_example_only_has_placeholders():
    example = (PROJECT_FOLDER / "backend" / ".env.example").read_text()
    secret_line = next(line for line in example.splitlines() if line.startswith("JWT_SECRET_KEY="))
    assert secret_line.split("=", 1)[1] in security.PLACEHOLDER_SECRET_KEYS


def test_responses_never_include_password_hashes(client):
    response = sign_up(client)
    body = response.get_data(as_text=True)
    assert "pbkdf2" not in body
    assert "password" not in response.get_json()["user"]


# ----- database rules (the second layer) -----
# these skip app.py completely and talk to the database directly,
# to check the database itself refuses bad data

def try_to_save(flask_app, row):
    with flask_app.app_context():
        database.session.add(row)
        try:
            database.session.commit()
            return True
        except IntegrityError:
            database.session.rollback()
            return False


def test_database_refuses_bad_barcodes(client, flask_app):
    sign_up(client)
    assert try_to_save(flask_app, Scan(user_id=1, barcode="012345678905")) is True
    assert try_to_save(flask_app, Scan(user_id=1, barcode="1' OR '1'='1")) is False
    assert try_to_save(flask_app, Scan(user_id=1, barcode="123")) is False


def test_database_refuses_uppercase_emails(flask_app):
    assert try_to_save(flask_app, User(email="Sam@Example.com", password_hash="x")) is False


def test_database_refuses_bad_trigger_names(client, flask_app):
    sign_up(client)
    assert try_to_save(flask_app, Trigger(user_id=1, name="x")) is False
    assert try_to_save(flask_app, Trigger(user_id=1, name="garlic")) is True
