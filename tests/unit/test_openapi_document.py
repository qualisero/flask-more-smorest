"""Shared design: the generated OpenAPI document."""

from __future__ import annotations

from collections.abc import Iterator
from functools import cache
from http import HTTPStatus
from typing import Any

import pytest
from flask import Flask
from sqlalchemy.orm import Mapped, mapped_column

from flask_more_smorest import Api, BaseModel, CRUDBlueprint, UserBlueprint, db
from flask_more_smorest.perms.models import defaults as defaults_module


# Declared late and once: the per-module mapper cleanup would drop a module-level table.
@cache
def _doodad_model() -> type[BaseModel]:
    class OpenApiDoodad(BaseModel):
        __tablename__ = "openapi_doodads"

        name: Mapped[str] = mapped_column(db.String(40))

    return OpenApiDoodad


@pytest.fixture
def spec(unit_app: Flask, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    del unit_app.config["OPENAPI_VERSION"]
    monkeypatch.setattr(defaults_module.User, "PUBLIC_REGISTRATION", True, raising=False)
    api = Api(unit_app)
    Doodad = _doodad_model()
    api.register_blueprint(CRUDBlueprint("doodads", __name__, model=Doodad, schema=Doodad.Schema))
    api.register_blueprint(UserBlueprint())
    assert api.spec is not None
    return api.spec.to_dict()


def _operations(spec: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (method, path): op for path, item in spec["paths"].items() for method, op in item.items() if "responses" in op
    }


def _walk(node: Any) -> Iterator[tuple[str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def test_bearer_only_on_protected(spec: dict[str, Any]) -> None:
    assert spec["openapi"] == "3.1.0"
    assert list(spec["components"]["securitySchemes"]) == ["bearerAuth"]
    assert "security" not in spec
    ops = _operations(spec)
    assert ops["get", "/doodads/"]["security"] == [{"bearerAuth": []}]
    assert ops["get", "/api/users/me"]["security"] == [{"bearerAuth": []}]


def test_login_public_and_registration_without_security(spec: dict[str, Any]) -> None:
    ops = _operations(spec)
    assert "security" not in ops["post", "/api/users/login/"]
    assert "security" not in ops["post", "/api/users/"]


def test_each_operation_has_422_and_default_problem(spec: dict[str, Any]) -> None:
    for key, op in _operations(spec).items():
        errors = {code for code in op["responses"] if code == "default" or int(code) >= 400}
        assert errors == {"422", "default"}, key
    for name in (HTTPStatus(422).name, "DEFAULT_ERROR"):
        content = spec["components"]["responses"][name]["content"]
        assert content == {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}}
    assert set(spec["components"]["schemas"]["Problem"]["properties"]) == {
        "type",
        "title",
        "status",
        "detail",
        "instance",
        "fields",
        "errors",
    }
    assert "Error" not in spec["components"]["schemas"]


def test_list_has_x_pagination_header(spec: dict[str, Any]) -> None:
    headers = _operations(spec)["get", "/doodads/"]["responses"]["200"]["headers"]
    assert headers == {"X-Pagination": {"$ref": "#/components/headers/X-Pagination"}}
    content = spec["components"]["headers"]["X-Pagination"]["content"]["application/json"]
    assert content == {"schema": {"$ref": "#/components/schemas/PaginationMetadata"}}


def test_no_dangling_refs(spec: dict[str, Any]) -> None:
    for key, value in _walk(spec):
        if key == "$ref":
            _, _, section, name = value.split("/")
            assert name in spec["components"][section], value


def test_no_null_defaults(spec: dict[str, Any]) -> None:
    assert ("default", None) not in list(_walk(spec))


def test_health_not_listed(spec: dict[str, Any]) -> None:
    assert "/health" not in spec["paths"]


def test_path_variable_default(spec: dict[str, Any]) -> None:
    assert "/doodads/{open_api_doodad_id}" in spec["paths"]
    assert "/api/users/{user_id}" in spec["paths"]


def test_no_bearer_when_auth_disabled(unit_app: Flask) -> None:
    unit_app.config["DISABLE_AUTH"] = True
    api = Api(unit_app)
    api.register_blueprint(UserBlueprint())
    assert api.spec is not None
    assert not [op for op in _operations(api.spec.to_dict()).values() if "security" in op]
