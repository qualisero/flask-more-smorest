"""Delegated ownership, domain creation and set_roles with domain rows."""

import uuid

import pytest
from flask import Flask
from flask.testing import FlaskClient
from flask_jwt_extended import create_access_token

from flask_more_smorest import Api, CRUDBlueprint, UserBlueprint, db
from flask_more_smorest.perms.models import defaults as defaults_module
from flask_more_smorest.perms.user_context import ROLE_SUPERADMIN


@pytest.fixture
def client(unit_app: Flask) -> FlaskClient:
    api = Api(unit_app)
    for name, model in (
        ("tokens", defaults_module.Token),
        ("settings", defaults_module.UserSetting),
        ("domains", defaults_module.Domain),
    ):
        api.register_blueprint(CRUDBlueprint(name, __name__, model=model, schema=model.Schema))
    api.register_blueprint(UserBlueprint(register=False))
    return unit_app.test_client()


def _user(app: Flask, *roles: str) -> uuid.UUID:
    with app.app_context():
        user = defaults_module.User(email=f"{uuid.uuid4()}@example.com", password="secret", roles=list(roles))
        db.session.add(user)
        db.session.commit()
        return user.id


def _headers(app: Flask, user_id: uuid.UUID) -> dict[str, str]:
    with app.app_context():
        return {"Authorization": f"Bearer {create_access_token(identity=str(user_id))}"}


@pytest.mark.parametrize(
    ("url", "model_name", "values"),
    [("tokens", "Token", {"token": "t"}), ("settings", "UserSetting", {"key": "k"})],
)
def test_owner_cannot_give_record_away(
    client: FlaskClient, unit_app: Flask, url: str, model_name: str, values: dict[str, str]
) -> None:
    # Resolved here: a class held from collection time can outlive its mapper.
    model = getattr(defaults_module, model_name)
    owner, other = _user(unit_app), _user(unit_app)
    with unit_app.app_context():
        record = model(user_id=owner, **values)
        db.session.add(record)
        db.session.commit()
        record_id = record.id

    resp = client.patch(f"/{url}/{record_id}", headers=_headers(unit_app, owner), json={"user_id": str(other)})

    assert resp.status_code == 403
    with unit_app.app_context():
        assert db.session.get_one(model, record_id).user_id == owner


def test_create_without_user_id_is_refused(client: FlaskClient, unit_app: Flask) -> None:
    resp = client.post("/settings/", headers=_headers(unit_app, _user(unit_app)), json={"key": "k"})
    # The column default only applies at insert, after the check: no owner yet.
    assert resp.status_code == 403


def test_only_admins_create_domains(client: FlaskClient, unit_app: Flask) -> None:
    body = {"name": "d", "display_name": "D"}
    assert client.post("/domains/", headers=_headers(unit_app, _user(unit_app)), json=body).status_code == 403
    assert client.post("/domains/", headers=_headers(unit_app, _user(unit_app, "admin")), json=body).status_code == 201


def test_set_roles_with_a_domain_row(client: FlaskClient, unit_app: Flask) -> None:
    superadmin, user_id = _user(unit_app, ROLE_SUPERADMIN), _user(unit_app)
    with unit_app.app_context():
        domain = defaults_module.Domain(name="d", display_name="D")
        db.session.add(domain)
        db.session.commit()
        domain_id = domain.id
        db.session.add(defaults_module.UserRole(user_id=user_id, role="user", domain_id=domain_id))
        db.session.commit()

    def rows() -> list[tuple[str, uuid.UUID | None]]:
        with unit_app.app_context():
            stmt = db.select(defaults_module.UserRole).filter_by(user_id=user_id)
            return sorted((r.role, r.domain_id) for r in db.session.scalars(stmt))

    url, headers = f"/api/users/{user_id}", _headers(unit_app, superadmin)
    resp = client.patch(url, headers=headers, json={"roles": ["ADMIN"]})
    assert resp.status_code == 422
    assert "roles" in resp.get_json()["errors"]["json"]
    assert rows() == [("USER", domain_id)]

    assert client.patch(url, headers=headers, json={"roles": ["ADMIN", "USER"]}).status_code == 200
    assert rows() == [("ADMIN", None), ("USER", domain_id)]

    with unit_app.app_context():
        db.session.get_one(defaults_module.User, user_id).set_roles(["ADMIN", "USER"])
        db.session.commit()
    assert rows() == [("ADMIN", None), ("USER", domain_id)]


def test_role_names_default_to_base_role_enum(client: FlaskClient, unit_app: Flask) -> None:
    url, headers = f"/api/users/{_user(unit_app)}", _headers(unit_app, _user(unit_app, "admin"))
    resp = client.patch(url, headers=headers, json={"roles": ["EDITOR"]})
    assert resp.status_code == 422
    assert resp.get_json()["errors"]["json"]["roles"] == {"0": ["Must be one of: SUPERADMIN, ADMIN, USER."]}
    assert client.patch(url, headers=headers, json={"roles": ["user"]}).status_code == 422
    assert client.patch(url, headers=headers, json={"roles": ["USER"]}).get_json()["roles"] == ["USER"]
