"""Read/Create/Update schemas and relationships shared with more-fastapi."""

import enum
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from flask import Flask
from flask.testing import FlaskClient
from flask_jwt_extended import create_access_token
from sqlalchemy.orm import Mapped, mapped_column, relationship

from flask_more_smorest import Api, CRUDBlueprint, UserBlueprint, db
from flask_more_smorest.perms.base_perms_model import BasePermsModel
from flask_more_smorest.sqla.schema import crud_schemas


class Colour(enum.Enum):
    RED = "r"


@pytest.fixture(scope="module", autouse=True)
def _models() -> None:
    """Define the models late: the cleanup after every other test module unmaps all classes."""
    global Owner, Shelf, Book, defaults_module
    from flask_more_smorest.perms.models import defaults as defaults_module

    class Owner(BasePermsModel):
        __tablename__ = "y5_owner"
        name: Mapped[str] = mapped_column(sa.String(50))
        hidden: Mapped[bool] = mapped_column(sa.Boolean, default=False)

        def _can_read(self, user: Any) -> bool:
            return not self.hidden

    class Shelf(BasePermsModel):
        __tablename__ = "y5_shelf"
        __schema_relationships__ = ("owner", "books")
        name: Mapped[str] = mapped_column(sa.String(50))
        owner_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("y5_owner.id"))
        owner: Mapped[Owner | None] = relationship()
        books: Mapped[list["Book"]] = relationship(back_populates="shelf")

        def _can_read(self, user: Any) -> bool:
            return True

        def _can_write(self, user: Any) -> bool:
            return True

        def _can_create(self, user: Any) -> bool:
            return True

    class Book(BasePermsModel):
        __tablename__ = "y5_book"
        __schema_relationships__ = ("shelf",)
        title: Mapped[str] = mapped_column(sa.String(50))
        note: Mapped[str | None] = mapped_column(sa.Text)
        colour: Mapped[Colour] = mapped_column(sa.Enum(Colour), default=Colour.RED)
        hidden: Mapped[bool] = mapped_column(sa.Boolean, default=False)
        shelf_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("y5_shelf.id"))
        shelf: Mapped[Shelf | None] = relationship(back_populates="books")

        def _can_read(self, user: Any) -> bool:
            return not self.hidden

        def _can_write(self, user: Any) -> bool:
            return True

        def _can_create(self, user: Any) -> bool:
            return True


@pytest.fixture
def app(unit_app: Flask, monkeypatch: pytest.MonkeyPatch) -> Flask:
    unit_app.config["ROLES"] = ["superadmin", "admin", "sub_admin", "editor", "writer"]
    api = Api(unit_app)
    for model in (Shelf, Book):
        name = model.__tablename__
        api.register_blueprint(CRUDBlueprint(name, __name__, model=model, schema=model.Schema, url_prefix=f"/{name}/"))
    api.register_blueprint(UserBlueprint(register=False))
    monkeypatch.setattr(defaults_module.User, "PUBLIC_REGISTRATION", True, raising=False)
    api.register_blueprint(UserBlueprint("public", url_prefix="/public/"))
    return unit_app


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


def _shelf(app: Flask, hidden_owner: bool = False) -> str:
    """A shelf with an owner, one visible and one hidden book."""
    with app.app_context():
        shelf = Shelf(name="s", owner=Owner(name="o", hidden=hidden_owner))
        shelf.books = [Book(title="seen"), Book(title="unseen", hidden=True)]
        db.session.add(shelf)
        db.session.commit()
        return str(shelf.id)


def _spec(client: FlaskClient) -> dict[str, Any]:
    return client.application.extensions["flask-smorest"]["apis"][""]["ext_obj"].spec.to_dict()["components"]["schemas"]


def _as(app: Flask, *roles: str) -> tuple[uuid.UUID, dict[str, str]]:
    with app.app_context():
        user = defaults_module.User(email=f"{uuid.uuid4()}@example.com", password="secret", roles=list(roles))
        db.session.add(user)
        db.session.commit()
        return user.id, {"Authorization": f"Bearer {create_access_token(identity=str(user.id))}"}


def _new_user(*roles: str) -> dict[str, Any]:
    return {"email": "new@example.com", "password": "secret123", "roles": list(roles)}


def _stored(app: Flask, email: str = "new@example.com") -> list[str] | None:
    with app.app_context():
        user = db.session.execute(db.select(defaults_module.User).filter_by(email=email)).scalar_one_or_none()
        return None if user is None else user.role_names


def test_three_components_named() -> None:
    assert [s.__name__ for s in crud_schemas(Book.Schema)] == ["BookReadSchema", "BookCreateSchema", "BookUpdateSchema"]


def test_read_all_required_server_fields_read_only() -> None:
    read = crud_schemas(Book.Schema)[0]()
    assert all(f.required for f in read.fields.values())
    assert all(read.fields[n].dump_only for n in ("id", "created_at", "updated_at", "is_writable", "shelf"))


def test_update_refuses_null_on_not_null() -> None:
    update = crud_schemas(Book.Schema)[2]()
    assert update.validate({"note": None, "shelf_id": None}) == {}
    assert set(update.validate({"title": None})) == {"title"}


def test_write_drops_read_only_refuses_unknown(app: Flask) -> None:
    update = crud_schemas(Book.Schema)[2]()
    assert update.load({"id": "x", "shelf": {}, "title": "t"}) == {"title": "t"}
    assert set(update.validate({"nope": 1})) == {"nope"}
    user_update = crud_schemas(defaults_module.User.Schema)[2]()
    assert set(user_update.validate({"password_hash": "x"})) == {"password_hash"}


def test_write_only_not_in_read() -> None:
    read, create, _ = crud_schemas(defaults_module.User.Schema)
    assert "password_hash" not in read().fields
    assert "password_hash" not in create().fields


def test_enum_uses_names(client: FlaskClient) -> None:
    resp = client.post("/y5_book/", json={"title": "t", "colour": "RED"}, headers=_as(client.application, "admin")[1])
    assert resp.get_json()["colour"] == "RED"


def test_subclass_keeps_name() -> None:
    class BookPublicSchema(Book.Schema):
        pass

    assert crud_schemas(BookPublicSchema)[0].__name__ == "BookPublicReadSchema"


def test_nul_refused() -> None:
    create = crud_schemas(Book.Schema)[1]()
    for field in ("title", "note"):
        assert create.validate({"title": "t", field: "a\x00"})[field] == ["NUL characters are not allowed."]


def test_to_one_nested(client: FlaskClient) -> None:
    shelf_id = _shelf(client.application)
    body = client.get(f"/y5_shelf/{shelf_id}", headers=_as(client.application)[1]).get_json()
    assert body["owner"]["name"] == "o"
    assert {"books", "shelf"}.isdisjoint(body["books"][0])


def test_unreadable_to_one_is_null(client: FlaskClient) -> None:
    shelf_id = _shelf(client.application, hidden_owner=True)
    assert client.get(f"/y5_shelf/{shelf_id}", headers=_as(client.application)[1]).get_json()["owner"] is None


def test_unreadable_left_out_of_list(client: FlaskClient) -> None:
    _shelf(client.application)
    body = client.get("/y5_shelf/", headers=_as(client.application)[1]).get_json()
    assert [b["title"] for b in body[0]["books"]] == ["seen"]


def test_nested_component_name(client: FlaskClient) -> None:
    spec = _spec(client)
    # Owner names no relationships, Shelf does
    assert spec["OwnerRead"]["properties"]["name"]
    assert "owner" not in spec["ShelfNested"]["properties"]
    assert spec["BookRead"]["properties"]["shelf"]["readOnly"]


def test_two_statements_for_list(client: FlaskClient) -> None:
    for _ in range(3):
        _shelf(client.application)
    headers = _as(client.application)[1]
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    with client.application.app_context():
        engine = db.engine
    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        assert len(client.get("/y5_shelf/?page_size=10", headers=headers).get_json()) == 3
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)
    # one statement per named relationship, whatever the number of rows
    assert len([s for s in statements if "FROM y5_owner" in s]) == 1
    assert len([s for s in statements if "FROM y5_book" in s]) == 1


def test_get_body_sent_back_with_nested(client: FlaskClient) -> None:
    url = f"/y5_shelf/{_shelf(client.application)}"
    headers = _as(client.application, "admin")[1]
    body = client.get(url, headers=headers).get_json()
    resp = client.patch(url, json=body, headers=headers)
    assert resp.status_code == 200, resp.get_json()


def test_user_read_roles_are_names(client: FlaskClient) -> None:
    user_id, headers = _as(client.application, "writer", "editor")
    assert client.get(f"/api/users/{user_id}", headers=headers).get_json()["roles"] == ["EDITOR", "WRITER"]
    assert client.get("/api/users/me", headers=headers).get_json()["roles"] == ["EDITOR", "WRITER"]


def test_user_create_has_no_old_password() -> None:
    from flask_more_smorest.perms.user_schemas import UserSchema

    _, create, update = crud_schemas(UserSchema)
    assert "old_password" not in create().fields
    assert "old_password" in update().fields
    assert {"password", "roles"} <= create().load_fields.keys()


def test_public_registration_cannot_give_itself_a_role(client: FlaskClient) -> None:
    assert client.post("/public/", json=_new_user("SUPERADMIN")).status_code == 403
    assert _stored(client.application) is None
    assert client.post("/public/", json=_new_user()).status_code == 201


@pytest.mark.parametrize("role", ["SUPERADMIN", "ADMIN", "SUB_ADMIN"])
def test_admin_cannot_grant_admin_tier_role(client: FlaskClient, role: str) -> None:
    headers = _as(client.application, "admin")[1]
    assert client.post("/api/users/", json=_new_user(role), headers=headers).status_code == 403
    assert _stored(client.application) is None
    other, _ = _as(client.application)
    assert client.patch(f"/api/users/{other}", json={"roles": [role]}, headers=headers).status_code == 403
    with client.application.app_context():
        assert db.session.scalar(sa.select(sa.func.count()).select_from(defaults_module.UserRole)) == 1


def test_unknown_role_name_is_refused_and_the_document_lists_the_names(client: FlaskClient) -> None:
    names = ["SUPERADMIN", "ADMIN", "SUB_ADMIN", "EDITOR", "WRITER"]
    resp = client.post("/api/users/", json=_new_user("EDITOR", "NOPE"), headers=_as(client.application, "admin")[1])
    assert resp.status_code == 422
    assert resp.get_json()["errors"]["json"]["roles"] == {"1": [f"Must be one of: {', '.join(names)}."]}
    assert _stored(client.application) is None
    spec = _spec(client)
    for schema in ("UserCreate", "UserUpdate"):
        assert spec[schema]["properties"]["roles"]["items"]["enum"] == names
    assert "enum" not in spec["UserRead"]["properties"]["roles"]["items"]


def test_admin_gives_plain_role_and_nobody_changes_own(client: FlaskClient) -> None:
    user_id, headers = _as(client.application, "admin")
    resp = client.post("/api/users/", json=_new_user("EDITOR"), headers=headers)
    assert resp.get_json()["roles"] == ["EDITOR"], resp.get_json()
    resp = client.patch(f"/api/users/{resp.get_json()['id']}", json={"roles": ["WRITER"]}, headers=headers)
    assert resp.get_json()["roles"] == ["WRITER"], resp.get_json()
    assert client.patch(f"/api/users/{user_id}", json={"roles": []}, headers=headers).status_code == 403


def test_nested_user_has_its_own_component(app: Flask, client: FlaskClient) -> None:
    # Declared here: its relationship needs the user model that the app fixture registers.
    class Note(BasePermsModel):
        __tablename__ = "y5_note"
        __schema_relationships__ = ("author",)
        author_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
        author: Mapped[defaults_module.User | None] = relationship()

    api = app.extensions["flask-smorest"]["apis"][""]["ext_obj"]
    api.register_blueprint(CRUDBlueprint("notes", __name__, model=Note, schema=Note.Schema, url_prefix="/notes/"))
    spec = _spec(client)
    assert {"UserRead", "UserNested"} <= spec.keys()
    assert "UserRead1" not in spec
