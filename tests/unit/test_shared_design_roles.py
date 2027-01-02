"""Roles, role routes and self-protection shared with more-fastapi."""

import uuid

import pytest
from flask import Flask
from flask.testing import FlaskClient
from flask_jwt_extended import create_access_token
from flask_smorest import Blueprint as SmorestBlueprint

from flask_more_smorest import ROLE_ADMIN, Api, UserBlueprint, db, get_current_user
from flask_more_smorest.error.exceptions import ForbiddenError, UnprocessableEntity
from flask_more_smorest.perms.models import defaults as defaults_module
from flask_more_smorest.perms.perms_blueprint import PermsBlueprintMixin


class _Blueprint(SmorestBlueprint, PermsBlueprintMixin):
    pass


@pytest.fixture
def client(unit_app: Flask) -> FlaskClient:
    unit_app.config["ROLES"] = ["admin", "user", "manager", "auditor", "other", "zeta", "alpha", "a", "b", "c"]
    bp = _Blueprint("reports", __name__)

    @bp.route("/reports")
    @bp.role_endpoint("manager", "auditor")
    def reports() -> str:
        return "ok"

    api = Api(unit_app)
    api.register_blueprint(bp)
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


def _get(user_id: uuid.UUID) -> defaults_module.User:
    return db.session.get_one(defaults_module.User, user_id)


def _rows(user_id: uuid.UUID) -> list[str]:
    stmt = db.select(defaults_module.UserRole).filter_by(user_id=user_id)
    return sorted(r.role for r in db.session.scalars(stmt))


def test_role_names_sorted(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app, "zeta", "Alpha")
    with unit_app.app_context():
        assert _get(user_id).role_names == ["ALPHA", "ZETA"]


def test_set_roles_adds_and_removes(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app, "a", "b")
    with unit_app.app_context():
        _get(user_id).set_roles(["b", "c"])
        db.session.commit()
        assert _rows(user_id) == ["B", "C"]


def test_set_roles_never_duplicates(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app)
    with unit_app.app_context():
        db.session.add(defaults_module.Domain(name="d", display_name="D"))
        db.session.commit()
        for _ in range(2):
            _get(user_id).set_roles(["a", "A"])
            db.session.commit()
        assert _rows(user_id) == ["A"]


def test_set_roles_keeps_domain_rows(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app)
    with unit_app.app_context():
        domain = defaults_module.Domain(name="d", display_name="D")
        db.session.add(domain)
        db.session.flush()
        db.session.add(defaults_module.UserRole(user_id=user_id, role="a", domain_id=domain.id))
        db.session.commit()
        _get(user_id).set_roles(["a", "b"])
        db.session.commit()
        assert _rows(user_id) == ["A", "B"]
        rows = db.session.scalars(db.select(defaults_module.UserRole).filter_by(user_id=user_id))
        added = next(r for r in rows if r.role == "B")
        assert added.domain_id is None


def test_role_endpoint_allows_role(client: FlaskClient, unit_app: Flask) -> None:
    headers = _headers(unit_app, _user(unit_app, "auditor"))
    assert client.get("/reports", headers=headers).status_code == 200


def test_role_endpoint_refuses_with_text(client: FlaskClient, unit_app: Flask) -> None:
    resp = client.get("/reports", headers=_headers(unit_app, _user(unit_app, "other")))
    assert resp.status_code == 403
    assert resp.get_json()["detail"] == "One of these roles is required: MANAGER, AUDITOR."
    assert client.get("/reports").status_code == 401


def test_admin_passes_role_endpoint(client: FlaskClient, unit_app: Flask) -> None:
    headers = _headers(unit_app, _user(unit_app, ROLE_ADMIN))
    assert client.get("/reports", headers=headers).status_code == 200


def test_role_endpoint_name_must_be_in_roles(unit_app: Flask) -> None:
    unit_app.config["ROLES"] = ["manager"]
    bp = _Blueprint("typo", __name__)
    bp.role_endpoint("managr", ROLE_ADMIN)  # the admin roles are always accepted
    with pytest.raises(ValueError, match="role_endpoint: MANAGR not in ROLES"):
        Api(unit_app).register_blueprint(bp)


def test_role_row_name_must_be_in_roles(unit_app: Flask) -> None:
    unit_app.config["ROLES"] = ["manager"]
    with unit_app.app_context():
        assert defaults_module.UserRole(role="admin").role == "ADMIN"  # the admin roles are always accepted
        with pytest.raises(UnprocessableEntity, match="NOPE is not a role"):
            defaults_module.UserRole(role="nope")


def test_admin_cannot_change_own_roles(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app, "admin")
    with unit_app.test_request_context(headers=_headers(unit_app, user_id)):
        with pytest.raises(ForbiddenError, match="Only another admin can change your roles"):
            _get(user_id).update(roles=[])
        _get(user_id).update(roles=["admin"])
        assert _rows(user_id) == ["ADMIN"]


def test_user_cannot_set_roles_of_another(client: FlaskClient, unit_app: Flask) -> None:
    other, user_id = _user(unit_app), _user(unit_app)
    with unit_app.test_request_context(headers=_headers(unit_app, other)):
        with pytest.raises(ForbiddenError):
            _get(user_id).update(roles=["admin"])
        db.session.commit()
        assert _rows(user_id) == []


def test_admin_cannot_delete_self(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app, "admin")
    resp = client.delete(f"/api/users/{user_id}", headers=_headers(unit_app, user_id))
    assert resp.status_code == 403
    assert resp.get_json()["detail"] == "Only another admin can delete your account."


def test_admin_cannot_disable_self(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app, "admin")
    resp = client.patch(f"/api/users/{user_id}", headers=_headers(unit_app, user_id), json={"is_enabled": False})
    assert resp.status_code == 403
    assert resp.get_json()["detail"] == "Only another admin can enable or disable an account."


def test_get_current_user_accepts_session(client: FlaskClient, unit_app: Flask) -> None:
    user_id = _user(unit_app)
    with unit_app.test_request_context(headers=_headers(unit_app, user_id)):
        user = get_current_user(session=db.session)
        assert user is not None
        assert user.id == user_id


def test_roles_read_back_can_be_sent_again(client: FlaskClient, unit_app: Flask) -> None:
    admin, other = _user(unit_app, "admin"), _user(unit_app)
    with unit_app.app_context():
        db.session.add(defaults_module.Domain(name="d", display_name="D"))
        db.session.commit()
    headers = _headers(unit_app, admin)
    assert client.patch(f"/api/users/{other}", headers=headers, json={"roles": ["USER"]}).status_code == 200
    for user_id in (other, admin):
        roles = client.get(f"/api/users/{user_id}", headers=headers).get_json()["roles"]
        assert client.patch(f"/api/users/{user_id}", headers=headers, json={"roles": roles}).status_code == 200
