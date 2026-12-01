"""
app.py - SafeBite's API. The phone app talks to these routes.

Start it with:  python app.py
Security rules live in security.py. Secrets live in .env (never in code).
"""

import logging
import os
import secrets
from http import HTTPStatus
from datetime import timedelta
from functools import wraps

from dotenv import load_dotenv
from flask import Blueprint, Flask, current_app, jsonify, request
from flask_jwt_extended import (
    JWTManager,
    create_access_token,
    get_jwt_identity,
    jwt_required,
    set_access_cookies,
    unset_jwt_cookies,
)
from flask_migrate import Migrate, stamp, upgrade
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

import security
from models import Product, Scan, Trigger, User, database
from services import food_lookup, matching
from services.food_lookup import get_product

# pull secrets (secret key, database password) from .env into the environment
load_dotenv()

RECENT_SCANS_LIMIT = 20  # scans shown in History
LOGIN_TOKEN_LIFETIME = timedelta(days=7)  # how long a login lasts
DEFAULT_PORT = 5001  # Macs use 5000 for AirPlay
MAX_SWAPS = 3  # safer swaps to suggest
MAX_SWAP_CATEGORIES_TO_TRY = 2  # most specific category, then one step up

# rate limits: (attempts, seconds)
FAILED_LOGINS_PER_ACCOUNT = (5, 15 * 60)  # wrong passwords for one email
LOGINS_PER_DEVICE = (30, 15 * 60)  # logins from one device, any email
SIGNUPS_PER_DEVICE = (10, 60 * 60)  # new accounts from one device

# kept as names so tests and messages can use them
MAX_FAILED_LOGINS = FAILED_LOGINS_PER_ACCOUNT[0]
MAX_SIGNUPS = SIGNUPS_PER_DEVICE[0]

MAX_REQUEST_SIZE_BYTES = 32 * 1024  # anything bigger gets turned away

# hash of a random password nobody knows. Unknown emails get checked against it,
# so a wrong email takes as long as a wrong password (no timing hints).
DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_hex(16), method="pbkdf2:sha256")

MIGRATIONS_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations")

# migrations that match databases made before we used migrations
REVISION_FIRST_TABLES = "0001_first_tables"
REVISION_TRIGGERS_AND_PRODUCTS = "0002_triggers_and_products"

migrate = Migrate()
api_routes = Blueprint("api", __name__, url_prefix="/api")


# ----- helpers -----

def error_response(message, status_code):
    """Errors always look like {"error": "..."}."""
    return jsonify({"error": message}), status_code


def read_email_and_password_from_request():
    """Gets the email and password, and only accepts plain text."""
    request_body = request.get_json(silent=True) or {}
    email = request_body.get("email")
    password = request_body.get("password")
    # a list or {"$ne": ""} instead of text becomes "" (no tricks)
    email = email.strip().lower() if isinstance(email, str) else ""
    password = password if isinstance(password, str) else ""
    return email, password


def get_rate_limiter(name):
    return current_app.extensions["safebite_rate_limiters"][name]


def too_many_attempts_response(limiter, key):
    minutes = max(1, round(limiter.seconds_until_unblocked(key) / 60))
    return error_response(f"Too many tries. Wait {minutes} minute(s) and try again.", 429)


def wants_cookie_login():
    """The website asks for a cookie login; the phone app gets a token instead."""
    request_body = request.get_json(silent=True) or {}
    return request_body.get("use_cookie") is True


def login_success_response(user, status_code=200):
    """Makes a signed login token.

    Phone app: the token comes back in the response, and the phone keeps it in its
    secure keychain. Website: the token goes in an httpOnly cookie instead, which
    JavaScript can't read, so a malicious script on the page can't steal it.
    """
    login_token = create_access_token(identity=str(user.id))
    if wants_cookie_login():
        response = jsonify({"user": user.to_dict()})
        set_access_cookies(response, login_token)
        return response, status_code
    return jsonify({"token": login_token, "user": user.to_dict()}), status_code


def get_logged_in_user():
    """The user id comes from the signed token, never from what the app sends."""
    user_id = int(get_jwt_identity())
    return database.session.get(User, user_id)


def login_required(route_function):
    """Blocks the route without a valid login, then hands it the user."""
    @wraps(route_function)
    @jwt_required()
    def route_with_user(*args, **kwargs):
        user = get_logged_in_user()
        if user is None:  # valid token, deleted account
            return error_response("Account not found. Log in again.", 401)
        return route_function(user, *args, **kwargs)

    return route_with_user


def get_trigger_names(user):
    """What this user avoids, like ["milk", "garlic"]."""
    user_triggers = Trigger.query.filter_by(user_id=user.id).order_by(Trigger.id).all()
    return [trigger.name for trigger in user_triggers]


def build_profile_response(user):
    return jsonify({
        "triggers": get_trigger_names(user),
        "catalog": matching.get_catalog_for_app(),
    })


def build_scan_details(scan, product, trigger_names, lookup_status):
    """A scan + its product + a verdict worked out fresh from current triggers."""
    scan_details = scan.to_dict()
    scan_details["product"] = product.to_dict() if product is not None else None
    scan_details.update(matching.evaluate_product(product, trigger_names, lookup_status))
    return scan_details


# A note on SQL injection: every query below goes through SQLAlchemy
# (filter_by, get, add). It sends user input to the database as data, separate
# from the SQL, so input like ' OR 1=1 -- is just text. Never build SQL with
# f-strings or +. test_security.py fails if anyone tries.


# ----- routes anyone can use -----

@api_routes.get("/health")
def health_check():
    return jsonify({"status": "ok"})


@api_routes.post("/register")
def register():
    """Makes an account and logs them in."""
    email, password = read_email_and_password_from_request()

    # stop one device from mass-making accounts
    signup_limiter = get_rate_limiter("signups")
    signup_key = request.remote_addr
    if signup_limiter.is_blocked(signup_key):
        return too_many_attempts_response(signup_limiter, signup_key)

    # the app checks these too, but never trust the app
    if not security.is_valid_email(email):
        return error_response("Enter a valid email address.", 400)
    if len(password) < security.MIN_PASSWORD_LENGTH:
        return error_response(
            f"Password must be at least {security.MIN_PASSWORD_LENGTH} characters.", 400
        )
    if len(password) > security.MAX_PASSWORD_LENGTH:
        return error_response(
            f"Password can be at most {security.MAX_PASSWORD_LENGTH} characters.", 400
        )
    if security.is_common_password(password):
        return error_response("That password is too common. Pick something harder to guess.", 400)

    if User.query.filter_by(email=email).first() is not None:
        return error_response("An account with that email already exists. Log in instead.", 409)

    new_user = User(email=email)
    new_user.set_password(password)  # only the hash gets saved
    database.session.add(new_user)
    try:
        database.session.commit()
    except IntegrityError:  # same email signed up at the same instant
        database.session.rollback()
        return error_response("An account with that email already exists. Log in instead.", 409)

    signup_limiter.record_attempt(signup_key)
    return login_success_response(new_user, status_code=201)


@api_routes.post("/login")
def login():
    """Logs in if the email and password match."""
    email, password = read_email_and_password_from_request()

    # two limits: wrong guesses on one account, and total tries from one device
    # (the second stops trying one password against lots of emails)
    account_limiter = get_rate_limiter("failed_logins")
    device_limiter = get_rate_limiter("logins_per_device")
    account_key = f"{request.remote_addr}|{email}"
    device_key = request.remote_addr
    for limiter, key in [(account_limiter, account_key), (device_limiter, device_key)]:
        if limiter.is_blocked(key):
            return too_many_attempts_response(limiter, key)
    device_limiter.record_attempt(device_key)

    user = User.query.filter_by(email=email).first()

    if user is None:
        check_password_hash(DUMMY_PASSWORD_HASH, password)  # same timing as a real check
        password_is_right = False
    else:
        password_is_right = user.check_password(password)

    # same message for wrong email and wrong password (no hints about who has an account)
    if not password_is_right:
        account_limiter.record_attempt(account_key)
        return error_response("Email or password is incorrect.", 401)

    account_limiter.reset(account_key)
    return login_success_response(user)


@api_routes.post("/logout")
def logout():
    """Website only: deletes the login cookie. (The phone just forgets its token.)"""
    response = jsonify({"message": "Logged out."})
    unset_jwt_cookies(response)
    return response


# ----- routes that need a login -----
# every query here is filtered by user.id, so you only ever see your own data

@api_routes.get("/me")
@login_required
def get_current_user(user):
    """The app uses this to check a saved login still works."""
    return jsonify({"user": user.to_dict()})


@api_routes.post("/scans")
@login_required
def save_scan(user):
    """Looks up a barcode, checks it against your triggers, and saves it."""
    request_body = request.get_json(silent=True) or {}
    barcode = request_body.get("barcode")
    barcode = barcode.strip() if isinstance(barcode, str) else ""
    barcode_type = security.clean_barcode_type(request_body.get("barcode_type"))

    if not barcode:
        return error_response("No barcode was sent.", 400)
    # numbers only: it goes into the database and into a web address
    if not security.is_valid_barcode(barcode):
        return error_response("Barcodes are 6 to 14 numbers long.", 400)

    product = get_product(barcode)  # None = Open Food Facts didn't answer
    lookup_status = matching.LOOKUP_OK if product is not None else matching.LOOKUP_FAILED

    new_scan = Scan(user_id=user.id, barcode=barcode, barcode_type=barcode_type)
    database.session.add(new_scan)
    database.session.commit()

    scan_details = build_scan_details(new_scan, product, get_trigger_names(user), lookup_status)
    return jsonify({"scan": scan_details}), 201


@api_routes.get("/scans")
@login_required
def list_recent_scans(user):
    """Your recent scans with fresh verdicts, newest first."""
    recent_scans = (
        Scan.query.filter_by(user_id=user.id)
        .order_by(Scan.scanned_at.desc(), Scan.id.desc())
        .limit(RECENT_SCANS_LIMIT)
        .all()
    )

    # load all their products in one query
    scanned_barcodes = {scan.barcode for scan in recent_scans}
    saved_products = Product.query.filter(Product.barcode.in_(scanned_barcodes)).all()
    products_by_barcode = {product.barcode: product for product in saved_products}

    trigger_names = get_trigger_names(user)
    scan_list = []
    for scan in recent_scans:
        product = products_by_barcode.get(scan.barcode)
        lookup_status = matching.LOOKUP_OK if product else matching.LOOKUP_NOT_ATTEMPTED
        scan_list.append(build_scan_details(scan, product, trigger_names, lookup_status))

    return jsonify({"scans": scan_list})


@api_routes.get("/profile")
@login_required
def get_profile(user):
    return build_profile_response(user)


@api_routes.put("/profile")
@login_required
def update_profile(user):
    """Replaces your trigger list with the one sent."""
    request_body = request.get_json(silent=True) or {}
    requested_triggers = request_body.get("triggers")
    if not isinstance(requested_triggers, list):
        return error_response("Send your triggers as a list.", 400)

    cleaned_trigger_names = []
    for raw_name in requested_triggers:
        cleaned_name = matching.clean_trigger_name(raw_name)  # letters, numbers, spaces, - and ' only
        if cleaned_name is None:
            # don't echo their input back, it could be anything
            return error_response(
                "One of those can't be added. Use letters, numbers, spaces, "
                f"or hyphens, {matching.MIN_CUSTOM_TRIGGER_LENGTH}-"
                f"{matching.MAX_CUSTOM_TRIGGER_LENGTH} characters long.",
                400,
            )
        if cleaned_name not in cleaned_trigger_names:
            cleaned_trigger_names.append(cleaned_name)

    if len(cleaned_trigger_names) > matching.MAX_TRIGGERS_PER_USER:
        return error_response(f"You can add up to {matching.MAX_TRIGGERS_PER_USER} triggers.", 400)

    Trigger.query.filter_by(user_id=user.id).delete()
    for trigger_name in cleaned_trigger_names:
        database.session.add(Trigger(user_id=user.id, name=trigger_name))
    database.session.commit()

    return build_profile_response(user)

# -- deleting account --
def check_password_or_block(user, password):
    """Returns an error response if they can't delete right now, or None if the password is right."""
    limiter = get_rate_limiter("failed_logins")
    key = f"{request.remote_addr}|{user.email}"
    #too many wrong guesses already, so make them wait
    if limiter.is_blocked(key):
        return too_many_attempts_response(limiter, key)

    if user.check_password(password):
        return None

    #wrong password: count it, and say so (403, so the apps don't log you out over a typo)
    limiter.record_attempt(key)
    return error_response("That password isn't right, so nothing was deleted.", HTTPStatus.FORBIDDEN)

def delete_everything_for(user):
    """Removes the user's triggers, scans, and account in one save."""
    Trigger.query.filter_by(user_id=user.id).delete()
    database.session.delete(user) #scans go with it (cascade in models.py)
    database.session.commit()

@api_routes.delete("/account")
@login_required
def delete_account(user):
    """Deletes your account and everything tied to it. Needs your password to confirm."""
    _, password = read_email_and_password_from_request()

    problem = check_password_or_block(user, password)
    if problem:
        return problem
    delete_everything_for(user)

    response = jsonify({"message": "Your account and all your data were deleted."})
    unset_jwt_cookies(response)
    return response
@api_routes.get("/products/<barcode>/swaps")
@login_required
def find_safer_swaps(user, barcode):
    """Similar products that come back Safe for you."""
    # URL parts are user input too
    if not security.is_valid_barcode(barcode):
        return error_response("Barcodes are 6 to 14 numbers long.", 400)

    trigger_names = get_trigger_names(user)
    if not trigger_names:
        return jsonify({
            "swaps": [],
            "message": "Add what you avoid in your Profile first, so we know what's safe for you.",
        })

    product = get_product(barcode)
    if product is None:
        return error_response("Couldn't reach the food database. Try again in a minute.", 503)

    category_names = product.category_names or []
    if not product.was_found or not category_names:
        return jsonify({
            "swaps": [],
            "message": "We don't know what kind of product this is, so we can't suggest swaps.",
        })

    swaps = []
    # most specific category first, then one step broader
    for category_name in reversed(category_names[-MAX_SWAP_CATEGORIES_TO_TRY:]):
        try:
            similar_products = food_lookup.search_similar_products(category_name, exclude_barcode=barcode)
        except food_lookup.FoodLookupError:
            return error_response("Couldn't reach the food database. Try again in a minute.", 503)

        for similar_product in similar_products:
            result = matching.evaluate_product(similar_product, trigger_names)
            if result["verdict"] == matching.VERDICT_SAFE:
                swaps.append(similar_product.to_dict())
            if len(swaps) == MAX_SWAPS:
                break
        if swaps:
            break

    message = "" if swaps else "Couldn't find a similar product that's safe for you yet."
    return jsonify({"swaps": swaps, "message": message})


# ----- app setup -----

def use_psycopg2_driver(database_url):
    """Newer SQLAlchemy needs the PostgreSQL driver spelled out."""
    for plain_prefix in ("postgresql://", "postgres://"):
        if database_url.startswith(plain_prefix):
            return "postgresql+psycopg2://" + database_url[len(plain_prefix):]
    return database_url


def create_app(config_overrides=None):
    """Builds the app. Tests pass config_overrides for a throwaway database."""
    flask_app = Flask(__name__)

    # secrets come from .env only. No fallbacks: a default in the code is on GitHub for anyone to see
    flask_app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
        "DATABASE_URL", "postgresql://localhost/safebite"  # no password in this one, so it's fine
    )
    flask_app.config["JWT_SECRET_KEY"] = os.environ.get("JWT_SECRET_KEY", "")
    flask_app.config["JWT_ACCESS_TOKEN_EXPIRES"] = LOGIN_TOKEN_LIFETIME
    # only accept tokens signed one way (blocks "alg: none" and similar tricks)
    flask_app.config["JWT_ALGORITHM"] = "HS256"
    flask_app.config["JWT_DECODE_ALGORITHMS"] = ["HS256"]

    # logins come in two ways: a header (phone app) or a cookie (website)
    flask_app.config["JWT_TOKEN_LOCATION"] = ["headers", "cookies"]
    flask_app.config["JWT_ACCESS_COOKIE_PATH"] = "/api/"  # only sent to the API
    flask_app.config["JWT_COOKIE_SAMESITE"] = "Strict"  # never sent from other sites
    flask_app.config["JWT_SESSION_COOKIE"] = False  # lasts 7 days, like the phone login
    # cookie logins need a matching X-CSRF-TOKEN header on anything that changes data,
    # so another site can't secretly make your browser send requests (CSRF)
    flask_app.config["JWT_COOKIE_CSRF_PROTECT"] = True
    # https-only cookies. Off for local http testing; turn on in .env once hosted on https
    flask_app.config["JWT_COOKIE_SECURE"] = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
    flask_app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_SIZE_BYTES

    if config_overrides:
        flask_app.config.update(config_overrides)

    # refuse to start with a missing, short, or placeholder secret key
    security.check_secret_key(flask_app.config["JWT_SECRET_KEY"])

    flask_app.config["SQLALCHEMY_DATABASE_URI"] = use_psycopg2_driver(
        flask_app.config["SQLALCHEMY_DATABASE_URI"]
    )

    database.init_app(flask_app)
    token_manager = JWTManager(flask_app)

    # login errors in our {"error": ...} format
    @token_manager.unauthorized_loader
    def handle_missing_token(reason):
        return error_response("You need to log in first.", 401)

    @token_manager.invalid_token_loader
    def handle_invalid_token(reason):
        return error_response("Your login is invalid. Log in again.", 401)

    @token_manager.expired_token_loader
    def handle_expired_token(token_header, token_payload):
        return error_response("Your login expired. Log in again.", 401)

    flask_app.register_blueprint(api_routes)

    # fresh rate limiters per app (so each test starts clean)
    flask_app.extensions["safebite_rate_limiters"] = {
        "failed_logins": security.RateLimiter(*FAILED_LOGINS_PER_ACCOUNT),
        "logins_per_device": security.RateLimiter(*LOGINS_PER_DEVICE),
        "signups": security.RateLimiter(*SIGNUPS_PER_DEVICE),
    }

    flask_app.after_request(security.add_security_headers)

    # 404s, "too big", etc. come back as JSON
    @flask_app.errorhandler(HTTPException)
    def handle_http_error(http_error):
        return error_response(http_error.description, http_error.code)

    # crashes: full details go to the Terminal, the app only gets a plain message
    # (details could show code, file paths, or database info)
    @flask_app.errorhandler(Exception)
    def handle_crash(crash):
        logging.getLogger(__name__).exception("Something crashed")
        database.session.rollback()
        return error_response("Something went wrong on our end. Try again.", 500)

    # render_as_batch lets migrations change columns on SQLite (used by tests)
    migrate.init_app(flask_app, database, directory=MIGRATIONS_FOLDER, render_as_batch=True)

    return flask_app


def prepare_database(flask_app):
    """Runs any migrations that haven't run yet."""
    with flask_app.app_context():
        existing_tables = set(inspect(database.engine).get_table_names())

        # old databases (from before migrations) get marked with what they already have
        if "alembic_version" not in existing_tables:
            if {"triggers", "products"} <= existing_tables:
                stamp(revision=REVISION_TRIGGERS_AND_PRODUCTS)
            elif "users" in existing_tables:
                stamp(revision=REVISION_FIRST_TABLES)

        upgrade()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", DEFAULT_PORT))
    flask_app = create_app()

    # optional: migrations use a powerful database account, the app uses a limited one
    # (so even an injected DROP TABLE can't work). See SECURITY.md.
    migration_database_url = os.environ.get("MIGRATION_DATABASE_URL")
    if migration_database_url:
        prepare_database(create_app({"SQLALCHEMY_DATABASE_URI": migration_database_url}))
    else:
        prepare_database(flask_app)

    # 0.0.0.0 = your phone can reach it over Wi-Fi.
    # Debugger OFF: it lets anyone on the network run code on your laptop.
    # use_reloader still restarts the server when you save a file.
    flask_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=True)
