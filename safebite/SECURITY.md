# SafeBite security notes

SafeBite stores emails, passwords, and health info (allergies, IBD triggers),
so the backend and database are locked down. Here's what's in place and how
to check it.

## At a glance

| Threat | What stops it |
|---|---|
| SQL injection | SQLAlchemy keeps input separate from SQL + database CHECK rules + a limited database account |
| Leaked secrets | Secrets live only in `.env` (ignored by git), and a test fails if one shows up in the code |
| Password guessing | 5 wrong tries per account, 30 tries per device, then a wait |
| Weak passwords | 8-128 characters, and common ones like `password123` are rejected |
| Fake login tokens | Strong secret key required, and only one signing method (HS256) accepted |
| Finding out who has an account | Same message *and* same timing for a wrong email or wrong password |
| Sneaky input | Strict rules for barcodes, emails, and trigger names; 32 KB request limit |
| Error messages leaking info | Crashes send a plain message; details only go to the Terminal |
| Network attacks on your laptop | Flask's debugger is off |
| Stealing the login from the website | httpOnly cookie JavaScript can't read, plus CSRF tokens and a Content Security Policy |

`backend/test_security.py` has 56 tests that actually try these attacks.
All passing = every attack failed.

## SQL injection

The classic attack is typing this as your email:

```
' OR '1'='1
```

If the server glued text into SQL, that would match every user. SafeBite never
does that. Every query goes through SQLAlchemy:

```python
User.query.filter_by(email=email).first()
```

SQLAlchemy sends the SQL and the email to PostgreSQL **separately**
(a "parameterized query"), so the email is only ever treated as text.

Two backup layers, in case a bug ever slips through:

1. **Database rules** (migration `0004_security_rules`): barcodes must be 6-14
   digits, emails lowercase, trigger names 2-60 characters. PostgreSQL itself
   refuses anything else.
2. **A limited database account** (`backend/db/create_app_user.sql`): it can
   only read and write rows. `DROP TABLE users` just fails. Setup is below.

A tripwire test also fails if anyone adds raw SQL to the app code later.

## Keeping secrets secret

SafeBite doesn't use any paid API keys (Open Food Facts is free and keyless).
Its secrets are the **JWT secret key** (signs logins) and your **database
password**, if you set one. The rules:

- **Secrets go in `backend/.env` only.** It's in `.gitignore`, so git never uploads it.
- **No fallbacks in the code.** The server refuses to start if the secret key
  is missing, under 32 characters, or still the placeholder.
- **`.env.example` only has placeholders.** A test checks this.
- **Nothing secret in the phone app.** Anything in an app can be pulled out of it,
  so the key stays on the backend. Your login token is kept in the phone's secure keychain.
- **A test scans the code** for things that look like secrets (passwords in
  database URLs, hard-coded keys, GitHub/AWS/OpenAI-style keys, private keys).

**Check that `.env` was never committed:**

```bash
git ls-files | grep "\.env$"        # should print nothing
git log --all --oneline -- "*.env"  # should print nothing
```

**If it was:** removing the file isn't enough, since it's still in the history.
Make a **new** secret key (and a new database password, if there was one), put
them in `.env`, then stop tracking the file:

```bash
git rm --cached backend/.env
git commit -m "Stop tracking .env"
```

The old key is now useless, even though it's still in the history.

## Passwords and logins

- **Hashed with PBKDF2-SHA256** and a random salt. The real password is never
  stored, and the hash is never sent to the app.
- **Rate limits:** 5 wrong passwords for one account in 15 minutes, or 30 login
  attempts from one device (stops trying one password on lots of accounts).
  Sign-ups: 10 per hour per device.
- **Common passwords rejected**, like `password123` and `12345678`.
- **No hints:** a wrong email and a wrong password get the same message and take
  the same time.

## Login tokens

- Signed with the secret key from `.env`, and expire after 7 days.
- Only HS256 tokens are accepted. Tokens with a different secret, a different
  signing method, or no signature (`"alg": "none"`) are all rejected.
- Your user id comes from the signed token, never from what the app sends, and
  every query is filtered by it, so you only ever see your own data.

## The website (web/)

The phone keeps its login in the secure keychain. Browsers don't have one, and
anything in `localStorage` can be read by any script on the page. So the website
logs in differently:

- **httpOnly cookie:** Flask puts the login in a cookie that JavaScript can't
  read at all, so a malicious script can't steal it. It's `SameSite=Strict`
  (other sites can't make your browser send it) and only goes to `/api/`.
- **CSRF tokens:** cookies get sent automatically, so a sneaky site could try to
  make your browser send a request for you. Anything that changes data needs an
  `X-CSRF-TOKEN` header that only our own page can read, or Flask says no.
- **Logout** asks Flask to delete the cookie, so it's really gone.
- **Content Security Policy** on the built site: the browser only runs our own
  scripts and only talks to our own server.
- **Headers:** no framing (clickjacking), no file-type guessing, and the camera
  is only allowed for our own page.
- **`npm audit`:** 0 known vulnerabilities in the website's packages.

Once it's hosted on https, set `COOKIE_SECURE=true` in `.env` so the cookie is
only ever sent over https.

## Input and server settings

- **Barcodes:** 6-14 digits (`[0-9]`, since Python's `isdigit()` also accepts
  digits like "٣"). Checked before they go into the database or a web address.
- **Emails/passwords** must be plain text, so tricks like `{"$ne": ""}` fail.
- **Trigger names:** letters, numbers, spaces, hyphens, apostrophes only.
- **Requests** over 32 KB are refused.
- **Product images** must be `https://` links.
- **Headers** on every response: no file-type guessing, no framing, no caching,
  and HTTPS-only once it's hosted.
- **Debugger off**, since it lets anyone on the network run code on your laptop.

## How to test it

```bash
cd backend
source .venv/bin/activate
pytest test_security.py -v   # the 56 attack tests
pytest                       # all 116 tests
pip install pip-audit && pip-audit -r requirements.txt   # known holes in libraries
```

## Setting up the limited database account (optional, recommended)

1. From the `backend` folder, with a long password you make up:
   ```bash
   psql -d safebite -v app_password='your-app-password' -f db/create_app_user.sql
   ```
2. In `backend/.env`, replace the database line with:
   ```
   DATABASE_URL=postgresql://safebite_app:your-app-password@localhost/safebite
   MIGRATION_DATABASE_URL=postgresql://localhost/safebite
   ```
   The app uses the limited account; migrations use yours.
3. Start Flask like normal: `python app.py`

`permission denied for table ...` usually means `MIGRATION_DATABASE_URL` is missing.

## Still to do

- **HTTPS for the backend:** right now the phone talks to Flask over plain http
  on the local network. Hosting it online fixes this.
- **Logging out everywhere:** logging out deletes the token from the phone, but
  the token works until it expires (7 days).
- **Shared rate limits:** they live in memory, so they reset on restart and
  only work with one server.
- **Sign-up reveals taken emails:** a small hint, slowed down by the sign-up limit.
