"""Sign in with username and password; no outside service and no registering. Admins make the
accounts on the Accounts page (username, password, role) and send the details to the person
themselves; for a forgotten password they set a new one. Nobody changes their own password yet.

Accounts live in Postgres (DATABASE_URL) with scrypt password hashes; the session is a signed,
http-only cookie for 7 days. Sessions carry a stamp of the password hash, so a new password or a
removed account ends them (within ACCOUNTS_TTL seconds, the accounts cache). Who is an admin is
read on every request: the usernames in ADMIN_USERS (fixed: not changed in the app) and the
accounts given the admin role. ADMIN_USERS accounts are made at startup, and one without a
password finds a one-time link in the server log to choose it. Without SECRET_KEY sign-in is off
and every visitor is a local admin, as in development; LOGIN_REQUIRED (set in the Dockerfile)
makes the server refuse to start that way.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from functools import lru_cache

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from . import schemas as s

SESSION = "session"
SESSION_DAYS, LINK_DAYS = 7, 7
ACCOUNTS_TTL = 30  # seconds a removed account or an old password stays signed in, at most
MAX_FAILS, FAIL_MINUTES = 10, 15  # wrong passwords for one account before sign-in pauses
LOCAL = {"username": "", "name": "Local", "admin": True}

router = APIRouter(prefix="/api/auth", include_in_schema=False)


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def flag(name: str) -> bool:
    return env(name).lower() not in ("", "0", "false", "no")


def on() -> bool:
    return bool(env("SECRET_KEY"))


def admins() -> set[str]:
    return {u.strip().lower() for u in env("ADMIN_USERS").split(",") if u.strip()}


# --------------------------------------------------------------------------- accounts

ACCOUNTS = """CREATE TABLE IF NOT EXISTS account (
    username text PRIMARY KEY,
    name text NOT NULL,
    password text NOT NULL DEFAULT '',
    admin boolean NOT NULL DEFAULT false,
    created timestamptz NOT NULL DEFAULT now());
DO $$ BEGIN ALTER TABLE account RENAME COLUMN email TO username; EXCEPTION WHEN undefined_column THEN NULL; END $$;
ALTER TABLE account ADD COLUMN IF NOT EXISTS admin boolean NOT NULL DEFAULT false"""  # the last two: tables from before usernames


def db() -> psycopg.Connection:
    c = psycopg.connect(env("DATABASE_URL"), connect_timeout=5)
    c.execute(ACCOUNTS)
    return c


@lru_cache(maxsize=1)
def _accounts(tick: int) -> dict[str, tuple[str, str, bool]]:
    with db() as c:
        return {u: (n, p, a) for u, n, p, a in c.execute("SELECT username, name, password, admin FROM account")}


def accounts() -> dict[str, tuple[str, str, bool]]:
    """Every account as username: (name, password hash or '' until the log's link is used, admin
    role), read again every ACCOUNTS_TTL seconds and after every change made here."""
    return _accounts(int(time.time() // ACCOUNTS_TTL))


def start() -> None:
    """At startup: a hosted dashboard never runs without sign-in by accident; every admin has an
    account, and one without a password gets a link in the log."""
    missing = [v for v in ("SECRET_KEY", "DATABASE_URL", "ADMIN_USERS") if not env(v)]
    if missing and (on() or flag("LOGIN_REQUIRED")):
        raise RuntimeError(f"Sign-in needs {', '.join(missing)} (see backend/.env.example).")
    if not on():
        return
    with db() as c:
        for username in sorted(admins()):
            stored = c.execute("""INSERT INTO account (username, name) VALUES (%s, %s)
                ON CONFLICT (username) DO UPDATE SET username = EXCLUDED.username RETURNING password""",
                               (username, username.split("@")[0])).fetchone()[0]
            if not stored:
                domain = env("RAILWAY_PUBLIC_DOMAIN")
                site = f"https://{domain}" if domain else "http://localhost:5173"
                print(f"Choose the password of admin {username}: {site}{link(username, stored)}", flush=True)
    _accounts.cache_clear()


# --------------------------------------------------------------------------- passwords


def scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def hashed(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{scrypt(password, salt).hex()}"


def matches(password: str, stored: str) -> bool:
    """Whether the password fits the hash; as slow for no account, so timing tells nothing."""
    salt, _, digest = (stored or f"{'0' * 32}:").partition(":")
    return hmac.compare_digest(scrypt(password, bytes.fromhex(salt)).hex(), digest) and bool(stored)


# --------------------------------------------------------------------------- signed tokens


def mac(body: str) -> str:
    return hmac.new(env("SECRET_KEY").encode(), body.encode(), hashlib.sha256).hexdigest()


def sign(data: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")  # no cookie quoting
    return f"{body}.{mac(body)}"


def unsign(value: str | None, use: str) -> dict | None:
    """The token's data if it carries our signature, is meant for `use` and has not expired."""
    body, _, sig = (value or "").rpartition(".")
    if not body or not hmac.compare_digest(sig.encode(), mac(body).encode()):  # bytes: a cookie may hold anything
        return None
    data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return data if data.get("use") == use and data.get("exp", 0) > time.time() else None


def stamp(stored: str) -> str:
    return mac("password:" + stored)[:16]


def token(use: str, username: str, stored: str, days: int) -> str:
    """A session ('session') or a one-time link ('link'); both end when the password changes."""
    return sign({"use": use, "username": username, "v": stamp(stored), "exp": time.time() + days * 86400})


def holder(value: str | None, use: str) -> tuple[str, str, str, bool] | None:
    """(username, name, password hash, admin) of a valid token's account, if it still exists unchanged."""
    t = unsign(value, use) or {}
    name, stored, role = accounts().get(t.get("username"), (None, "", False))  # .get: tokens from before usernames
    if name is None or not hmac.compare_digest(t["v"], stamp(stored)):
        return None
    return t["username"], name, stored, role or t["username"] in admins()


def link(username: str, stored: str) -> str:
    return "/?invite=" + token("link", username, stored, LINK_DAYS)


# --------------------------------------------------------------------------- who is signed in


def user(request: Request) -> dict | None:
    """The signed-in user, or None; everyone is the local admin when sign-in is off."""
    if not on():
        return LOCAL
    h = holder(request.cookies.get(SESSION), "session")
    if h is None or not h[2]:
        return None
    return {"username": h[0], "name": h[1], "admin": h[3]}


def admin(request: Request) -> dict:
    """Dependency of the routes that change data, moderate feedback or manage accounts."""
    u = user(request)
    if u is None:
        raise HTTPException(401, "Sign in first.")
    if not u["admin"]:
        raise HTTPException(403, "Only admins can do this.")
    return u


def signed_in(response: Response, request: Request, username: str, stored: str) -> None:
    response.set_cookie(SESSION, token("session", username, stored, SESSION_DAYS), max_age=SESSION_DAYS * 86400,
                        path="/", httponly=True, samesite="lax", secure=request.url.scheme == "https")


FAILS: dict[str, list[float]] = {}  # ponytail: per process and lost on restart; one worker is enough


@router.post("/signin", status_code=204)
def signin(body: s.SignIn, request: Request, response: Response):
    now = time.time()
    fails = FAILS[body.username] = [t for t in FAILS.get(body.username, []) if t > now - FAIL_MINUTES * 60]
    if len(fails) >= MAX_FAILS:
        raise HTTPException(429, f"Too many wrong passwords: try again in {FAIL_MINUTES} minutes.")
    stored = accounts().get(body.username, ("", "", False))[1]
    if not matches(body.password, stored):
        if not stored:
            del FAILS[body.username]  # count only for real accounts, so the dict stays small
        else:
            fails.append(now)
        raise HTTPException(400, "Wrong username or password.")  # 401 would reload the page
    del FAILS[body.username]
    signed_in(response, request, body.username, stored)


@router.post("/password", status_code=204)
def set_password(body: s.NewPassword, request: Request, response: Response):
    """Choose the password of an ADMIN_USERS account with the link from the server log; signs in.
    Works once."""
    h = holder(body.link, "link")
    stored = hashed(body.password)
    with db() as c:
        done = h and c.execute("UPDATE account SET password = %s WHERE username = %s AND password = %s",
                               (stored, h[0], h[2])).rowcount
    _accounts.cache_clear()
    if not done:
        raise HTTPException(400, "This link has expired or was used already.")
    signed_in(response, request, h[0], stored)


@router.post("/logout")
def logout():
    r = RedirectResponse("/", status_code=303)
    r.delete_cookie(SESSION, path="/")
    return r


@router.get("/me", response_model=s.Session)
def me(request: Request):
    """Who is signed in (None when signed out) and whether sign-in is on."""
    return {"user": user(request), "login": on()}


@router.get("/accounts", response_model=list[s.Account], dependencies=[Depends(admin)])
def list_accounts():
    with db() as c:
        rows = c.execute("SELECT username, name, password <> '', admin, created FROM account ORDER BY lower(name)").fetchall()
    return [{"username": u, "name": n, "active": a, "admin": role or u in admins(), "fixed": u in admins(), "created": t}
            for u, n, a, role, t in rows]


@router.post("/accounts", status_code=204, dependencies=[Depends(admin)])
def add_account(body: s.NewAccount):
    """Make an account with the password the admin chose; they send the details to the person."""
    with db() as c:
        made = c.execute("""INSERT INTO account (username, name, password, admin) VALUES (%s, %s, %s, %s)
            ON CONFLICT (username) DO NOTHING""",
                         (body.username, body.name or body.username, hashed(body.password), body.admin)).rowcount
    _accounts.cache_clear()
    if not made:
        raise HTTPException(409, "This username is taken.")


@router.patch("/accounts/{username}", status_code=204, dependencies=[Depends(admin)])
def change_account(username: str, body: s.AccountChange):
    """Set a new password (for a forgotten one; the account's sessions end) or the role."""
    username = username.lower()
    if body.admin is not None and username in admins():
        raise HTTPException(422, "Admins in ADMIN_USERS are set on the server: change them there.")
    with db() as c:
        found = c.execute("UPDATE account SET password = coalesce(%s, password), admin = coalesce(%s, admin) WHERE username = %s",
                          (body.password and hashed(body.password), body.admin, username)).rowcount
    _accounts.cache_clear()
    if not found:
        raise HTTPException(404, "No such account.")


@router.delete("/accounts/{username}", status_code=204, dependencies=[Depends(admin)])
def remove(username: str):
    """Remove an account; its sessions end within ACCOUNTS_TTL seconds."""
    if username.lower() in admins():
        raise HTTPException(422, "Admins in ADMIN_USERS are set on the server: remove them there.")
    with db() as c:
        c.execute("DELETE FROM account WHERE username = %s", (username.lower(),))
    _accounts.cache_clear()
