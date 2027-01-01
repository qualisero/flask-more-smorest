"""Error bodies and texts shared with more-fastapi."""

import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from flask import Flask, abort
from flask.testing import FlaskClient
from flask_jwt_extended import create_access_token
from flask_smorest import Blueprint
from marshmallow import Schema, fields
from sqlalchemy.orm import Mapped, mapped_column

from flask_more_smorest import Api, db
from flask_more_smorest.crud.crud_blueprint import CRUDBlueprint
from flask_more_smorest.error.exceptions import ForbiddenError, NotFoundError, UnprocessableEntity
from flask_more_smorest.perms.base_perms_model import BasePermsModel
from flask_more_smorest.perms.models import defaults as defaults_module
from flask_more_smorest.perms.perms_blueprint import PermsBlueprintMixin


@pytest.fixture(scope="module", autouse=True)
def _models() -> None:
    """Define the model late: the cleanup after every other test module unmaps all classes."""
    global Toy

    class Toy(BasePermsModel):
        __tablename__ = "y6_toy"
        name: Mapped[str] = mapped_column(sa.String(50))
        hidden: Mapped[bool] = mapped_column(sa.Boolean, default=False)

        def _can_read(self, user: Any) -> bool:
            return not self.hidden

        def _can_create(self, user: Any) -> bool:
            return False


class Item(Schema):
    name = fields.String(required=True)


class Order(Schema):
    address = fields.Nested(Item, required=True)
    items = fields.List(fields.Nested(Item))


class PublicBlueprint(Blueprint, PermsBlueprintMixin):
    pass


@pytest.fixture
def client(unit_app: Flask) -> FlaskClient:
    api = Api(unit_app)
    blp = CRUDBlueprint("toys", __name__, model=Toy, schema=Toy.Schema, url_prefix="/toys/")

    api.register_blueprint(blp)

    orders = PublicBlueprint("orders", __name__)

    @orders.route("/order", methods=["POST"])
    @orders.public_endpoint
    @orders.arguments(Order)
    def order(data: dict[str, Any]) -> str:
        return ""

    api.register_blueprint(orders)
    return unit_app.test_client()


def _toy(app: Flask, hidden: bool = False) -> uuid.UUID:
    with app.app_context():
        toy = Toy(name="t", hidden=hidden)
        db.session.add(toy)
        db.session.commit()
        return toy.id


def _refusal(call: Any) -> ForbiddenError:
    with pytest.raises(ForbiddenError) as caught:
        call()
    return caught.value


def test_404_text_by_id(unit_app: Flask) -> None:
    missing = uuid.uuid4()
    with unit_app.app_context():
        for call in (lambda: Toy.get_or_404(missing), lambda: Toy.get_by_or_404(id=missing)):
            with pytest.raises(NotFoundError) as caught:
                call()
            assert caught.value.message == f"Toy with id={missing} doesn't exist."


def test_404_text_by_columns(unit_app: Flask) -> None:
    with unit_app.app_context(), pytest.raises(NotFoundError) as caught:
        Toy.get_by_or_404(name="x", hidden=False)
    assert caught.value.message == "Toy with name=x, hidden=False doesn't exist."


def test_403_texts_create_read_modify_delete(unit_app: Flask) -> None:
    hidden, shown = _toy(unit_app, hidden=True), _toy(unit_app)
    with unit_app.test_request_context():
        assert _refusal(Toy(name="n").save).message == "Cannot create Toy."
        assert _refusal(lambda: Toy.get(hidden)).message == f"Cannot read Toy (id={hidden})."
        toy = Toy.get_or_404(shown)
        assert _refusal(toy.save).message == f"Cannot modify Toy (id={shown})."
        assert _refusal(toy.delete).message == f"Cannot delete Toy (id={shown})."


def test_read_refusal_after_column_lookup_names_no_id(unit_app: Flask) -> None:
    _toy(unit_app, hidden=True)
    with unit_app.test_request_context():
        error = _refusal(lambda: Toy.get_by_or_404(name="t"))
        assert error.message == "Cannot read Toy."
        assert error.custom_args == {"operation": "read", "resource_type": "Toy"}


def test_403_fields(unit_app: Flask, client: FlaskClient) -> None:
    toy_id = _toy(unit_app)
    with unit_app.app_context():
        user = defaults_module.User(email="a@example.com", password="secret")
        db.session.add(user)
        db.session.commit()
        headers = {"Authorization": f"Bearer {create_access_token(identity=str(user.id))}"}
    response = client.delete(f"/toys/{toy_id}", headers=headers)
    assert response.status_code == 403
    assert response.get_json()["fields"]["resource_id"] == str(toy_id)
    with unit_app.test_request_context():
        assert _refusal(Toy.get_or_404(toy_id).delete).custom_args == {
            "operation": "delete",
            "resource_type": "Toy",
            "resource_id": str(toy_id),
        }


def test_schema_422_is_problem_json(client: FlaskClient) -> None:
    response = client.post("/order", json={})
    assert response.status_code == 422
    assert response.content_type == "application/problem+json"
    assert response.get_json() == {
        "type": "/errors/unprocessable_entity",
        "title": "Validation Error",
        "status": 422,
        "detail": "Invalid input data.",
        "instance": "/order",
        "errors": {"json": {"address": ["Missing data for required field."]}},
    }


def test_nested_and_list_item_errors_nest(client: FlaskClient) -> None:
    response = client.post("/order", json={"address": {}, "items": [{"name": "a"}, {}]})
    missing = ["Missing data for required field."]
    assert response.get_json()["errors"] == {"json": {"address": {"name": missing}, "items": {"1": {"name": missing}}}}


def test_unprocessable_accepts_maps(unit_app: Flask) -> None:
    with unit_app.test_request_context():
        error = UnprocessableEntity({"a": "bad", "b": ["x", "y"], "c": {"d": ["z"]}})
        body = error.make_error_response().get_json()
    assert body["detail"] == "Invalid input data."
    assert body["errors"] == {"json": {"a": ["bad"], "b": ["x", "y"], "c": {"d": ["z"]}}}


def test_no_errors_key_without_field(unit_app: Flask) -> None:
    with unit_app.test_request_context():
        assert "errors" not in UnprocessableEntity().make_error_response().get_json()


def test_default_message_is_title_with_full_stop(unit_app: Flask) -> None:
    with unit_app.app_context():
        assert NotFoundError().message == "Not Found."


def test_500_text(unit_app: Flask) -> None:
    unit_app.testing = False

    @unit_app.route("/boom")
    def boom() -> str:
        raise RuntimeError("secret")

    response = unit_app.test_client().get("/boom")
    assert response.status_code == 500
    assert response.get_json()["detail"] == "An internal error occurred."


def test_abort_403_text(unit_app: Flask) -> None:
    @unit_app.route("/nope")
    def nope() -> str:
        abort(403)

    body = unit_app.test_client().get("/nope").get_json()
    assert (body["title"], body["detail"]) == ("Forbidden", "Forbidden.")


def test_abort_500_text(unit_app: Flask) -> None:
    @unit_app.route("/broken")
    def broken() -> str:
        abort(500)

    assert unit_app.test_client().get("/broken").get_json()["detail"] == "An internal error occurred."
