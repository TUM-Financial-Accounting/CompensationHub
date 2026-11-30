"""Sign-in: the gate on every API route, admin-only writes, passwords and sessions. Accounts made
by admins and the server log's link write to TEST_DATABASE_URL, a throwaway Postgres (see
test_feedback.py)."""

import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import auth
from app.main import app

OLD = auth.hashed("old password")


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "key")
    monkeypatch.setenv("ADMIN_USERS", "Boss")
    accounts = {"boss": ("Boss", auth.hashed("boss password"), False),
                "ann": ("Ann", OLD, False), "new": ("New", "", False),
                "cy": ("Cy", auth.hashed("cy password"), True)}  # admin role given in the app
    monkeypatch.setattr(auth, "accounts", lambda: accounts)
    return accounts


def client(username=None, use="session", stored=None):
    c = TestClient(app, follow_redirects=False)  # no lifespan: the panel is not built
    if username:
        c.cookies.set(auth.SESSION, auth.token(use, username, auth.accounts()[username][1] if stored is None else stored, 1))
    return c


def test_off_without_secret_key_everyone_is_the_local_admin():
    me = client().get("/api/auth/me").json()
    assert me["login"] is False and me["user"]["admin"] is True


def test_refuses_to_start_half_configured(monkeypatch):
    monkeypatch.setenv("LOGIN_REQUIRED", "1")
    with pytest.raises(RuntimeError, match="SECRET_KEY, DATABASE_URL, ADMIN_USERS"):
        auth.start()


def test_every_api_route_needs_a_signed_in_user(people):
    assert client().get("/api/summary").status_code == 401
    assert client().get("/api/health").status_code == 200
    assert client().get("/api/auth/me").json()["user"] is None
    assert client("ann").get("/api/tables").status_code == 200
    forged = client()
    forged.cookies.set(auth.SESSION, auth.token("session", "ann", OLD, 1)[:-1] + "0")
    assert forged.get("/api/tables").status_code == 401
    before = client()  # a session from before usernames: signed out, not an error
    before.cookies.set(auth.SESSION, auth.sign({"use": "session", "email": "ann", "v": auth.stamp(OLD), "exp": 2e9}))
    assert before.get("/api/tables").status_code == 401
    assert client("ann", stored=OLD).get("/api/tables").status_code == 200
    assert client("new", use="link").get("/api/tables").status_code == 401  # a link is no session
    people["ann"] = ("Ann", auth.hashed("new password"), False)  # new password: old sessions end
    assert client("ann", stored=OLD).get("/api/tables").status_code == 401
    del people["ann"]  # removed account
    assert client("ann", stored=OLD).get("/api/tables").status_code == 401


def test_only_admins_change_data(people):
    ann = client("ann")
    assert ann.delete("/api/tables/execs/rows/999999").status_code == 403
    assert ann.post("/api/feedback/1/done", json={"done": True}).status_code == 403
    assert ann.get("/api/auth/accounts").status_code == 403
    assert ann.post("/api/auth/accounts", json={"username": "eve", "password": "eve password"}).status_code == 403
    assert ann.patch("/api/auth/accounts/ann", json={"admin": True}).status_code == 403
    assert ann.delete("/api/auth/accounts/new").status_code == 403
    assert client().post("/api/auth/register", json={"username": "eve", "password": "eve password"}).status_code >= 400  # gone
    boss = client("boss")  # ADMIN_USERS ignores case
    assert boss.get("/api/auth/me").json()["user"]["admin"] is True
    assert boss.delete("/api/tables/execs/rows/999999").status_code == 422  # past the gate
    assert client("cy").get("/api/auth/me").json()["user"]["admin"] is True


def test_sign_in_with_password(people):
    c = client()
    wrong = c.post("/api/auth/signin", json={"username": "ann", "password": "guess"})
    assert wrong.status_code == 400 and auth.SESSION not in wrong.cookies
    assert c.post("/api/auth/signin", json={"username": "new", "password": ""}).status_code == 400
    assert c.post("/api/auth/signin", json={"username": " Ann ", "password": "old password"}).status_code == 204
    assert c.get("/api/auth/me").json()["user"] == {"username": "ann", "name": "Ann", "admin": False}
    c.post("/api/auth/logout")
    c.cookies.clear()
    assert c.get("/api/auth/me").json()["user"] is None


def test_sign_in_pauses_after_too_many_wrong_passwords(people):
    c = client()
    for _ in range(auth.MAX_FAILS):
        c.post("/api/auth/signin", json={"username": "boss", "password": "guess"})
    r = c.post("/api/auth/signin", json={"username": "boss", "password": "boss password"})
    assert r.status_code == 429
    auth.FAILS.clear()


def signin(username, password):
    c = client()
    return c, c.post("/api/auth/signin", json={"username": username, "password": password}).status_code


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs a throwaway Postgres")
def test_admins_make_accounts(monkeypatch, capsys):
    for k, v in {"DATABASE_URL": os.environ["TEST_DATABASE_URL"], "SECRET_KEY": "key", "ADMIN_USERS": "boss"}.items():
        monkeypatch.setenv(k, v)
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as db:
        db.execute("DROP TABLE IF EXISTS account")
        # A table from before usernames: its accounts keep working, their address is the username.
        db.execute("""CREATE TABLE account (email text PRIMARY KEY, name text NOT NULL,
            password text NOT NULL DEFAULT '', created timestamptz NOT NULL DEFAULT now())""")
        db.execute("INSERT INTO account (email, name, password) VALUES ('old@example.org', 'Old', %s)", (OLD,))
    try:
        auth.start()  # the admin's account, and their link in the log
        first = capsys.readouterr().out.split("http://localhost:5173/?invite=")[1].strip()
        boss = client()
        assert boss.post("/api/auth/password", json={"link": first, "password": "boss password"}).status_code == 204
        assert client().post("/api/auth/password", json={"link": first, "password": "used again"}).status_code == 400
        assert signin("old@example.org", "old password")[1] == 204

        made = {"username": "Ada", "name": "Ada L.", "password": "ada password"}
        assert boss.post("/api/auth/accounts", json={**made, "password": "short"}).status_code == 422
        assert boss.post("/api/auth/accounts", json={**made, "username": "a da"}).status_code == 422
        assert boss.post("/api/auth/accounts", json=made).status_code == 204
        assert boss.post("/api/auth/accounts", json={**made, "username": "boss"}).status_code == 409
        ada, ok = signin("ada", "ada password")
        assert ok == 204 and ada.get("/api/auth/me").json()["user"] == {"username": "ada", "name": "Ada L.", "admin": False}
        assert boss.post("/api/auth/accounts", json={"username": "cy", "password": "cy password", "admin": True}).status_code == 204
        cy, _ = signin("cy", "cy password")
        assert cy.get("/api/auth/me").json()["user"] == {"username": "cy", "name": "cy", "admin": True}

        listed = {a["username"]: a for a in cy.get("/api/auth/accounts").json()}
        assert listed["ada"]["active"] and not listed["ada"]["admin"] and listed["boss"]["fixed"] and not listed["cy"]["fixed"]

        # A forgotten password: the admin sets a new one, and the old sessions end.
        assert boss.patch("/api/auth/accounts/Ada", json={"password": "forgot it"}).status_code == 204
        assert ada.get("/api/tables").status_code == 401
        assert signin("ada", "ada password")[1] == 400 and signin("ada", "forgot it")[1] == 204
        assert boss.patch("/api/auth/accounts/nobody", json={"admin": True}).status_code == 404

        # Roles: admins change them, except those in ADMIN_USERS.
        assert cy.patch("/api/auth/accounts/boss", json={"admin": False}).status_code == 422
        assert cy.delete("/api/auth/accounts/boss").status_code == 422
        assert boss.patch("/api/auth/accounts/cy", json={"admin": False}).status_code == 204
        assert cy.get("/api/auth/me").json()["user"]["admin"] is False
        assert cy.get("/api/auth/accounts").status_code == 403

        assert boss.delete("/api/auth/accounts/ada").status_code == 204
        assert signin("ada", "forgot it")[1] == 400
    finally:
        with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as db:
            db.execute("DROP TABLE IF EXISTS account")
        auth._accounts.cache_clear()
