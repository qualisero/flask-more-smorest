"""Shared design: schema exclusions, checked updates, unique domains and the documented schemas."""

from __future__ import annotations

import enum
from datetime import date
from decimal import Decimal
from functools import cache
from typing import Any

import pytest
import sqlalchemy as sa
from flask import Flask
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

from flask_more_smorest import Api, BaseModel, CRUDBlueprint, UserBlueprint, db
from flask_more_smorest.crud.crud_blueprint import CRUDMethod, MethodConfig
from flask_more_smorest.error.exceptions import ConflictError
from flask_more_smorest.perms.models import defaults as defaults_module


# Declared late and once: the per-module mapper cleanup would drop a module-level table.
@cache
def _note_model() -> type[BaseModel]:
    class ParityNote(BaseModel):
        __tablename__ = "parity_notes"

        name: Mapped[str] = mapped_column(db.String(40))
        deleted_at: Mapped[str | None] = mapped_column(db.String(40), nullable=True)

        @hybrid_property
        def shout(self) -> str:
            return self.name.upper()

    return ParityNote


def _client(app: Flask) -> Any:
    public: MethodConfig = {"public": True}
    Note = _note_model()
    api = Api(app)
    api.register_blueprint(
        CRUDBlueprint(
            "notes",
            __name__,
            model=Note,
            schema=Note.Schema,
            url_prefix="/notes/",
            methods={CRUDMethod.INDEX: public, CRUDMethod.POST: public, CRUDMethod.PATCH: public},
        )
    )
    api.register_blueprint(UserBlueprint())
    with app.app_context():
        db.create_all()
    return app.test_client()


def test_own_deleted_at_column_is_writable(unit_app: Flask) -> None:
    client = _client(unit_app)
    created = client.post("/notes/", json={"name": "a"}).get_json()
    patched = client.patch(f"/notes/{created['id']}", json={"deleted_at": "yesterday"})
    assert (patched.status_code, patched.get_json()["deleted_at"]) == (200, "yesterday")


def test_update_checks_every_name_first(unit_app: Flask) -> None:
    with unit_app.app_context():
        db.create_all()
        note = _note_model()(name="a").save()
        for name in ("shout", "nope"):
            changes: dict[str, Any] = {"name": "b", name: "x"}
            with pytest.raises(AttributeError, match=f"has no attribute {name}"):
                note.update(**changes)
            assert note.name == "a"


def test_stored_token_is_in_no_generated_schema(unit_app: Flask) -> None:
    schema = defaults_module.Token.Schema
    assert "token" not in [n for n, f in schema().fields.items() if not (f.load_only and f.dump_only)]


def test_domain_name_is_unique(unit_app: Flask) -> None:
    with unit_app.app_context():
        db.create_all()
        with defaults_module.Domain.bypass_perms():
            defaults_module.Domain(name="d", display_name="D").save()
            with pytest.raises((ConflictError, sa.exc.IntegrityError)):
                defaults_module.Domain(name="d", display_name="E").save()


def test_empty_password_is_422(unit_app: Flask) -> None:
    client = _client(unit_app)
    response = client.post("/api/users/login/", json={"email": "a@example.com", "password": ""})
    assert response.status_code == 422


def test_documented_schemas(unit_app: Flask) -> None:
    del unit_app.config["OPENAPI_VERSION"]
    _client(unit_app)
    with unit_app.app_context():
        spec = unit_app.extensions["flask-smorest"]["apis"][""]["ext_obj"].spec.to_dict()
    schemas = spec["components"]["schemas"]
    for name in ("ParityNoteRead", "UserRead", "Token", "Problem"):
        assert "additionalProperties" not in schemas[name], name
    for name in ("ParityNoteCreate", "UserCreate", "UserUpdate"):
        assert schemas[name]["additionalProperties"] is False, name
    header = spec["components"]["headers"]["X-Pagination"]["content"]["application/json"]["schema"]
    assert "additionalProperties" not in schemas[header["$ref"].rsplit("/", 1)[1]]
    assert sorted(schemas["Problem"]["required"]) == ["detail", "instance", "status", "title", "type"]
    assert "is_writable" not in schemas["Token"]["properties"]
    assert "maxLength" not in schemas["ParityNoteRead"]["properties"]["name"]
    assert "maxLength" not in schemas["UserRead"]["properties"]["email"]
    for name in ("UserCreate", "UserLogin"):
        assert schemas[name]["properties"]["password"]["minLength"] == 1
    assert schemas["UserUpdate"]["properties"]["password"]["minLength"] == 1
    create = schemas["UserCreate"]["properties"]
    assert (create["is_enabled"]["default"], create["roles"]["default"]) == (True, [])
    params = {p["name"]: p["schema"] for p in spec["paths"]["/notes/"]["get"]["parameters"]}
    assert (params["page"]["type"], params["page"]["default"]) == ("integer", 1)
    assert (params["page_size"]["type"], params["page_size"]["default"]) == ("integer", 20)
    assert not [n for n, s in params.items() if "writeOnly" in s]
    users = spec["paths"]["/api/users/"]["get"]["parameters"]
    assert not [
        p["name"]
        for p in users
        if "writeOnly" in p["schema"] or (p["name"] == "is_enabled" and "default" in p["schema"])
    ]


class ParityKind(enum.Enum):
    SOFT = "soft"
    HARD = "hard"


@cache
def _priced_model() -> type[BaseModel]:
    class ParityPriced(BaseModel):
        __tablename__ = "parity_priced"

        price: Mapped[Decimal | None] = mapped_column(db.Numeric(10, 2))
        kind: Mapped[ParityKind] = mapped_column(db.Enum(ParityKind), default=ParityKind.SOFT)
        born: Mapped[date | None] = mapped_column(db.Date)
        stock: Mapped[int] = mapped_column(default=0)
        active: Mapped[bool] = mapped_column(db.Boolean, default=True)
        fee: Mapped[Decimal] = mapped_column(db.Numeric(10, 2), default=Decimal("1.50"))

    return ParityPriced


both_openapi_versions = pytest.mark.parametrize("version", ["3.0.3", "3.1.0"])


def _priced_spec(app: Flask, version: str) -> dict[str, Any]:
    app.config["OPENAPI_VERSION"] = version
    Priced = _priced_model()
    api = Api(app)
    api.register_blueprint(CRUDBlueprint("priced", __name__, model=Priced, schema=Priced.Schema, url_prefix="/priced/"))
    spec: dict[str, Any] = api.spec.to_dict()
    return spec


@both_openapi_versions
def test_documented_decimal_types(unit_app: Flask, version: str) -> None:
    spec = _priced_spec(unit_app, version)
    schemas = spec["components"]["schemas"]
    read = schemas["ParityPricedRead"]["properties"]["price"]
    old = version == "3.0.3"
    assert (read["type"], read.get("nullable")) == (("string", True) if old else (["string", "null"], None))
    either = [{"type": "number"}, {"type": "string"}]
    nullable = [{**s, "nullable": True} for s in either] if old else [*either, {"type": "null"}]
    for name in ("ParityPricedCreate", "ParityPricedUpdate"):
        price = schemas[name]["properties"]["price"]
        assert price["anyOf"] == nullable, name
        assert "type" not in price
    params = {p["name"]: p["schema"] for p in spec["paths"]["/priced/"]["get"]["parameters"]}
    assert params["price__min"]["type"] == params["price__max"]["type"] == "number"


@both_openapi_versions
def test_documented_filters_are_not_nullable(unit_app: Flask, version: str) -> None:
    params = _priced_spec(unit_app, version)["paths"]["/priced/"]["get"]["parameters"]
    schemas = {p["name"]: p["schema"] for p in params}
    assert {"price__min", "born__from", "born__to", "kind__in"} <= set(schemas)
    for name, schema in schemas.items():
        for node in (schema, schema.get("items", {})):
            assert "null" not in str(node.get("type")), name
            assert not {"nullable", "writeOnly"} & set(node), name
            assert node.get("default", 0) is not None, name


@both_openapi_versions
def test_documented_create_defaults(unit_app: Flask, version: str) -> None:
    schemas = _priced_spec(unit_app, version)["components"]["schemas"]
    create = schemas["ParityPricedCreate"]["properties"]
    assert (create["stock"]["default"], create["kind"]["default"]) == (0, "SOFT")
    assert (create["active"]["default"], create["fee"]["default"]) == (True, "1.50")
    assert not [n for n in ("born", "price") if "default" in create[n]]
    for name in ("ParityPricedRead", "ParityPricedUpdate"):
        assert not [k for k, v in schemas[name]["properties"].items() if "default" in v], name
