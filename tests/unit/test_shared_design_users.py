"""Passwords, login and tokens shared with more-fastapi."""

from typing import Any
from unittest.mock import patch

import pytest
from flask import Flask
from flask.testing import FlaskClient
from flask_jwt_extended import create_access_token

from flask_more_smorest import Api, UserBlueprint, check_password, db, hash_password
from flask_more_smorest.perms.models import defaults as defaults_module
from flask_more_smorest.utils import dummy_hash


@pytest.fixture
def client(unit_app: Flask) -> FlaskClient:
    Api(unit_app).register_blueprint(UserBlueprint(register=False))
    return unit_app.test_client()


def _user(app: Flask, email: str, role: str | None = None, **kwargs: Any) -> str:
    with app.app_context():
        user = defaults_module.User(email=email, password="secret", **kwargs)
        db.session.add(user)
        db.session.flush()
        if role:
            db.session.add(defaults_module.UserRole(user_id=user.id, role=role))
        db.session.commit()
        return str(user.id)


def _login(client: FlaskClient, email: str, password: str = "secret") -> Any:
    return client.post("/api/users/login/", json={"email": email, "password": password})


def _headers(client: FlaskClient, email: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_login(client, email).get_json()['access_token']}"}


def test_password_hash_is_str(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app, "a@example.com")
    body = client.get(f"/api/users/{user_id}", headers=_headers(client, "a@example.com")).get_json()
    assert "password_hash" not in body
    with unit_app.app_context():
        user = db.session.scalars(db.select(defaults_module.User)).one()
        assert isinstance(user.password_hash, str)
        assert check_password("secret", user.password_hash)


def test_password_hash_cannot_be_sent(client: FlaskClient, unit_app: Flask) -> None:
    _user(unit_app, "admin@example.com", role="admin")
    url = f"/api/users/{_user(unit_app, 'a@example.com')}"
    own, admin = _headers(client, "a@example.com"), _headers(client, "admin@example.com")
    body = {"email": "b@example.com", "password": "secret", "password_hash": hash_password("planted")}
    assert client.patch(url, headers=own, json={"password_hash": body["password_hash"]}).status_code == 422
    assert client.post("/api/users/", headers=admin, json=body).status_code == 422
    assert _login(client, "a@example.com").status_code == 200
    assert _login(client, "b@example.com").status_code == 401
    with unit_app.app_context():
        assert "password_hash" not in defaults_module.User.Schema().load_fields


def test_own_password_needs_old_password(client: FlaskClient, unit_app: Flask) -> None:
    url = f"/api/users/{_user(unit_app, 'a@example.com')}"
    headers = _headers(client, "a@example.com")
    assert client.patch(url, headers=headers, json={"password": "new"}).status_code == 422
    wrong = client.patch(url, headers=headers, json={"password": "new", "old_password": "nope"})
    assert wrong.status_code == 422
    right = client.patch(url, headers=headers, json={"password": "new", "old_password": "secret"})
    assert right.status_code == 200
    assert _login(client, "a@example.com", "new").status_code == 200


def test_admin_sets_other_password(client: FlaskClient, unit_app: Flask) -> None:
    _user(unit_app, "admin@example.com", role="admin")
    url = f"/api/users/{_user(unit_app, 'a@example.com')}"
    resp = client.patch(url, headers=_headers(client, "admin@example.com"), json={"password": "new"})
    assert resp.status_code == 200
    assert _login(client, "a@example.com", "new").status_code == 200


def test_disabled_told_only_after_correct_password(client: FlaskClient, unit_app: Flask) -> None:
    _user(unit_app, "a@example.com", is_enabled=False)
    assert _login(client, "a@example.com", "wrong").get_json()["detail"] == "Invalid email or password."
    assert _login(client, "a@example.com").get_json()["detail"] == "Account is disabled."


def test_unknown_email_checks_dummy_hash(client: FlaskClient) -> None:
    with patch("flask_more_smorest.perms.user_blueprint.check_password", return_value=True) as check:
        resp = _login(client, "nobody@example.com")
    assert resp.status_code == 401
    check.assert_called_once_with("secret", dummy_hash())


def test_user_without_hash_refused(client: FlaskClient, unit_app: Flask) -> None:
    _user(unit_app, "a@example.com")
    with unit_app.app_context():
        db.session.execute(db.update(defaults_module.User).values(password_hash=None))
        db.session.commit()
    with patch("flask_more_smorest.perms.user_blueprint.check_password", return_value=True) as check:
        assert _login(client, "a@example.com").status_code == 401
    check.assert_called_once_with("secret", dummy_hash())


def test_login_uses_is_password_correct(client: FlaskClient, unit_app: Flask) -> None:
    _user(unit_app, "a@example.com")

    def only_other(self: defaults_module.User, password: str) -> bool:
        return password == "other"

    with patch.object(defaults_module.User, "is_password_correct", only_other):
        assert _login(client, "a@example.com", "other").status_code == 200
        assert _login(client, "a@example.com").status_code == 401


def test_login_sets_last_login_at(client: FlaskClient, unit_app: Flask) -> None:
    _user(unit_app, "a@example.com")
    user_cls = defaults_module.User
    # The default User has no such column (TimestampMixin adds it; see test_user_fully_extended).
    with (
        patch.object(user_cls, "last_login_at", None, create=True),
        patch.object(user_cls, "update") as update,
    ):
        assert _login(client, "a@example.com").status_code == 200
    assert update.call_args.kwargs["last_login_at"] is not None


def test_token_without_exp_refused(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app, "a@example.com")
    with unit_app.app_context():
        token = create_access_token(identity=user_id, expires_delta=False)
    resp = client.get("/api/users/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert resp.get_json()["detail"] == "Missing or invalid token."
