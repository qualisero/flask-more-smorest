"""Shared design: create status, page size limits, test helpers and health body."""

from __future__ import annotations

from collections.abc import Iterator
from functools import cache
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.orm import Mapped, mapped_column

from flask_more_smorest import Api, BaseModel, CRUDBlueprint, UserBlueprint, db
from flask_more_smorest.perms.models import defaults as defaults_module
from flask_more_smorest.testing import as_admin, as_user


# Declared late and once: the per-module mapper cleanup would drop a module-level table.
@cache
def _gadget_model() -> type[BaseModel]:
    class Gadget(BaseModel):
        __tablename__ = "shared_design_gadgets"

        name: Mapped[str] = mapped_column(db.String(40))

    return Gadget


@pytest.fixture
def client(unit_app: Flask, unit_api: Api) -> Iterator[FlaskClient]:
    Gadget = _gadget_model()

    unit_api.register_blueprint(CRUDBlueprint("gadgets", __name__, model=Gadget, schema=Gadget.Schema))
    unit_api.register_blueprint(
        CRUDBlueprint("unbounded", __name__, model=Gadget, schema=Gadget.Schema, max_page_size=None)
    )
    unit_api.register_blueprint(UserBlueprint())
    with unit_app.app_context():
        db.create_all()
        yield unit_app.test_client()
        db.session.remove()
        db.drop_all()


def _user(email: str) -> defaults_module.User:
    with defaults_module.User.bypass_perms():
        user = defaults_module.User(email=email, password="password123")
        user.save()
    return user


def test_create_answers_201(client: FlaskClient) -> None:
    with as_user(client, _user("a@example.com")):
        assert client.post("/gadgets/", json={"name": "x"}).status_code == 201


def test_default_max_page_size_100(client: FlaskClient) -> None:
    with as_user(client, _user("a@example.com")):
        assert client.get("/gadgets/?page_size=100").status_code == 200
        assert client.get("/gadgets/?page_size=101").status_code == 422


def test_page_size_zero_without_maximum(client: FlaskClient) -> None:
    with as_user(client, _user("a@example.com")):
        assert client.get("/unbounded/?page_size=0").status_code == 200


def test_page_size_zero_refused_with_maximum(client: FlaskClient) -> None:
    with as_user(client, _user("a@example.com")):
        assert client.get("/gadgets/?page_size=0").status_code == 422


def _me(client: FlaskClient, who: object) -> Any:
    with as_user(client, who):
        return client.get("/api/users/me").get_json()["email"]


def test_as_user_accepts_user_object(client: FlaskClient) -> None:
    user = _user("a@example.com")
    for who in (user, user.id, str(user.id)):
        assert _me(client, who) == "a@example.com"


def test_as_admin_refuses_non_admin(client: FlaskClient) -> None:
    user = _user("a@example.com")
    for who in (user, user.id):
        with pytest.raises(ValueError, match="as_admin needs a user with the admin role"):
            with as_admin(client, who):
                pass
    assert "HTTP_AUTHORIZATION" not in client.environ_base


def test_health_body_keys(client: FlaskClient) -> None:
    body: dict[str, str] = client.get("/health").get_json()
    assert set(body) == {"status", "database", "timestamp"}
    assert body["database"] == "connected"


def test_no_pagination_ignores_page_size(client: FlaskClient, unit_api: Api) -> None:
    Gadget = _gadget_model()
    unit_api.register_blueprint(
        CRUDBlueprint("nopage", __name__, model=Gadget, schema=Gadget.Schema, default_page_size=None)
    )
    with as_user(client, _user("a@example.com")):
        client.post("/gadgets/", json={"name": "x"})
        client.post("/gadgets/", json={"name": "y"})
        response = client.get("/nopage/?page_size=1")
    assert response.status_code == 200
    assert len(response.get_json()) == 2


def test_as_admin_refuses_missing_user(client: FlaskClient) -> None:
    deleted = _user("a@example.com")
    with defaults_module.User.bypass_perms():
        deleted.delete()
    for who in (defaults_module.User(email="b@example.com"), deleted):
        with pytest.raises(ValueError, match="as_admin needs a user with the admin role"):
            with as_admin(client, who):
                pass
