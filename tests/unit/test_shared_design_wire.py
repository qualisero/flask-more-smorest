"""Responses to the same requests as more-fastapi: is_writable, owner on create, framework errors, email."""

from typing import Any

import pytest
import sqlalchemy as sa
from flask import Flask, abort
from flask.testing import FlaskClient
from flask_jwt_extended import create_access_token
from flask_smorest import Blueprint
from flask_smorest import abort as smorest_abort
from sqlalchemy.orm import Mapped, mapped_column
from werkzeug.datastructures import WWWAuthenticate
from werkzeug.exceptions import Unauthorized

from flask_more_smorest import Api, UserBlueprint, db
from flask_more_smorest.crud.crud_blueprint import CRUDBlueprint
from flask_more_smorest.error.error_handlers import http_problem
from flask_more_smorest.perms import BasePermsModel, UserOwnershipMixin
from flask_more_smorest.perms.models import defaults as defaults_module
from flask_more_smorest.perms.perms_blueprint import PermsBlueprintMixin


@pytest.fixture(scope="module", autouse=True)
def _models() -> None:
    """Define the model late: the cleanup after every other test module unmaps all classes."""
    global Memo

    class Memo(UserOwnershipMixin, BasePermsModel):
        __tablename__ = "yf5_memo"
        text: Mapped[str] = mapped_column(sa.String(50))

        def _can_read(self, user: Any) -> bool:
            return True


class PublicBlueprint(Blueprint, PermsBlueprintMixin):
    pass


@pytest.fixture
def client(unit_app: Flask) -> FlaskClient:
    api = Api(unit_app)
    api.register_blueprint(CRUDBlueprint("memos", __name__, model=Memo, schema=Memo.Schema, url_prefix="/memos/"))
    api.register_blueprint(UserBlueprint(register=False))

    errors = PublicBlueprint("errors", __name__)

    @errors.route("/abort/<int:status>")
    @errors.public_endpoint
    def flask_abort(status: int) -> None:
        abort(status, description="Own text.")

    @errors.route("/smorest_abort/<int:status>")
    @errors.public_endpoint
    def with_message(status: int) -> None:
        smorest_abort(status, message="Own message.")

    api.register_blueprint(errors)
    return unit_app.test_client()


def _user(app: Flask, email: str, role: str | None = None) -> str:
    with app.app_context():
        user = defaults_module.User(email=email, password="secret")
        db.session.add(user)
        db.session.flush()
        if role:
            db.session.add(defaults_module.UserRole(user_id=user.id, role=role))
        db.session.commit()
        return str(user.id)


def _auth(client: FlaskClient, user_id: str) -> dict[str, str]:
    with client.application.app_context():
        return {"Authorization": f"Bearer {create_access_token(identity=user_id)}"}


def test_is_writable_follows_can_write(client: FlaskClient, unit_app: Flask) -> None:
    owner, other = _user(unit_app, "a@example.com"), _user(unit_app, "b@example.com")
    admin = _user(unit_app, "admin@example.com", role="admin")
    memo = client.post("/memos/", json={"text": "t"}, headers=_auth(client, owner)).get_json()
    assert memo["is_writable"] is True
    for user, expected in ((owner, True), (other, False), (admin, True)):
        headers = _auth(client, user)
        assert client.get(f"/memos/{memo['id']}", headers=headers).get_json()["is_writable"] is expected
        assert [m["is_writable"] for m in client.get("/memos/", headers=headers).get_json()] == [expected]
    with unit_app.app_context():
        assert db.session.scalars(db.select(Memo)).one().is_writable is True


def test_create_owner(client: FlaskClient, unit_app: Flask) -> None:
    plain, other = _user(unit_app, "a@example.com"), _user(unit_app, "b@example.com")
    admin = _user(unit_app, "admin@example.com", role="admin")
    headers = _auth(client, plain)
    for body in ({"text": "t"}, {"text": "t", "user_id": plain}):
        resp = client.post("/memos/", json=body, headers=headers)
        assert resp.status_code == 201
        assert resp.get_json()["user_id"] == plain
    refused = client.post("/memos/", json={"text": "t", "user_id": other}, headers=headers)
    assert refused.status_code == 403
    assert refused.get_json()["detail"] == "Cannot create Memo."
    given = client.post("/memos/", json={"text": "t", "user_id": other}, headers=_auth(client, admin))
    assert given.status_code == 201


def test_create_owner_by_relationship(client: FlaskClient, unit_app: Flask) -> None:
    plain, other = _user(unit_app, "a@example.com"), _user(unit_app, "b@example.com")
    with unit_app.test_request_context():
        me, them = (db.session.get(defaults_module.User, Memo._to_uuid(i)) for i in (plain, other))
        assert Memo(text="t", user=them).can_create(me) is False
        db.session.rollback()


@pytest.mark.parametrize(
    ("method", "url", "status", "type_", "title", "detail"),
    [
        ("get", "/nothing", 404, "/errors/not_found_error", "Not Found", "Not Found."),
        ("get", "/memos/not-a-uuid", 404, "/errors/not_found_error", "Not Found", "Not Found."),
        ("put", "/memos/", 405, "about:blank", "Method Not Allowed", "Method Not Allowed."),
        ("get", "/abort/409", 409, "/errors/conflict_error", "Conflict", "Own text."),
        ("get", "/abort/403", 403, "/errors/forbidden_error", "Forbidden", "Own text."),
        ("get", "/smorest_abort/404", 404, "/errors/not_found_error", "Not Found", "Own message."),
    ],
)
def test_framework_errors(
    client: FlaskClient, method: str, url: str, status: int, type_: str, title: str, detail: str
) -> None:
    resp = getattr(client, method)(url)
    assert resp.status_code == status
    assert resp.content_type == "application/problem+json"
    body = resp.get_json()
    body.pop("debug", None)  # ForbiddenError adds it in testing mode
    assert body == {"type": type_, "title": title, "status": status, "detail": detail, "instance": url}
    if status == 405:
        assert "POST" in resp.headers["Allow"]


def test_email_pattern(client: FlaskClient, unit_app: Flask) -> None:
    admin = _user(unit_app, "admin@example.com", role="admin")
    url = f"/api/users/{_user(unit_app, 'a@example.com')}"
    headers = _auth(client, admin)
    for email in ("not-an-email", "a@b\n"):
        for resp in (
            client.post("/api/users/", json={"email": email, "password": "secret"}, headers=headers),
            client.patch(url, json={"email": email}, headers=headers),
        ):
            assert resp.status_code == 422
            assert "email" in resp.get_json()["errors"]["json"]
    login = client.post("/api/users/login/", json={"email": "not-an-email", "password": "secret"})
    assert login.status_code == 401
    assert login.headers["WWW-Authenticate"] == "Bearer"
    schemas = client.application.extensions["flask-smorest"]["apis"][""]["ext_obj"].spec.to_dict()["components"]
    pattern = r"^[^@\s]+@[^@\s]+$"
    for name, expected in (("UserCreate", pattern), ("UserUpdate", pattern), ("UserLogin", None), ("UserRead", None)):
        assert schemas["schemas"][name]["properties"]["email"].get("pattern") == expected


def test_repeated_headers_are_kept(unit_app: Flask) -> None:
    error = Unauthorized(www_authenticate=[WWWAuthenticate("basic", {"realm": "x"}), WWWAuthenticate("bearer")])
    with unit_app.test_request_context():
        headers = http_problem(error)[2]
    assert [v.split()[0] for v in headers.getlist("WWW-Authenticate")] == ["Basic", "Bearer"]
