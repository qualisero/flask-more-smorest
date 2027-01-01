"""Integration tests for CRUD functionality.

This module tests the complete CRUD blueprint functionality with a real Flask app,
using up-to-date features from flask-smorest, SQLAlchemy, and marshmallow_sqlalchemy.
"""

import contextlib
import datetime as dt
import json
import uuid
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

import pytest
from apispec.ext.marshmallow import MarshmallowPlugin
from apispec.ext.marshmallow import resolver as default_resolver
from flask import Flask
from flask_smorest import Api
from marshmallow import Schema

from flask_more_smorest import BaseModel, CRUDBlueprint, db, init_db
from flask_more_smorest.perms import init_fms

if TYPE_CHECKING:
    from flask.testing import FlaskClient


@pytest.fixture
def app() -> Flask:
    """Create a Flask application for testing."""
    from flask_more_smorest.perms.models import defaults as defaults_module

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["API_TITLE"] = "CRUD Test API"
    app.config["API_VERSION"] = "v1"
    app.config["OPENAPI_VERSION"] = "3.0.2"
    app.config["SECRET_KEY"] = "test-secret-key-crud"

    init_fms(
        user=defaults_module.User,
        role=defaults_module.UserRole,
        token=defaults_module.Token,
        domain=defaults_module.Domain,
        setting=defaults_module.UserSetting,
    )
    # Initialize database
    init_db(app)

    return app


def custom_schema_name_resolver(schema: type[Schema], **kwargs: str | bool) -> str:
    """Custom schema name resolver that appends 'Partial' for partial schemas."""
    if getattr(schema, "partial", False):
        return default_resolver(schema) + "Partial"
    return default_resolver(schema)


@pytest.fixture
def api(app: Flask) -> Api:
    """Create API instance."""
    # NOTE: this is automatically added when using flask_more_smorest.Api instead of flask_smorest.Api
    ma_plugin = MarshmallowPlugin(schema_name_resolver=custom_schema_name_resolver)
    spec_kwargs = {"marshmallow_plugin": ma_plugin}

    return Api(app, spec_kwargs=spec_kwargs)


def _always_allowed(_self: Any) -> bool:
    """Permission hook for test models: everything is permitted."""
    return True


@pytest.fixture
def product_model(app: Flask) -> type[BaseModel]:
    """Create a Product model for testing."""

    rand_str = uuid.uuid4().hex
    class_name = f"Product_{rand_str}"

    ProductModel = type(
        class_name,
        (BaseModel,),
        {
            "__module__": __name__,
            "name": db.Column(db.String(100), nullable=False),
            "description": db.Column(db.String(500)),
            "price": db.Column(db.Float, nullable=False),
            "in_stock": db.Column(db.Boolean, default=True),
            "_can_read": _always_allowed,
            "_can_write": _always_allowed,
            "_can_create": classmethod(_always_allowed),
        },
    )

    with app.app_context():
        db.create_all()

    return ProductModel


@pytest.fixture
def product_blueprint(product_model: type[BaseModel]) -> Iterator[CRUDBlueprint]:
    """Create a CRUD blueprint for Product."""
    # We need to set up a mock module for the blueprint to import from
    import sys
    import types

    # Create a mock module
    mock_module = types.ModuleType("mock_module")
    # randstr = uuid.uuid4().hex
    setattr(mock_module, product_model.__name__, product_model)
    sys.modules["mock_module"] = mock_module

    try:
        blueprint = CRUDBlueprint(
            "products",
            __name__,
            model=product_model.__name__,
            model_import_name="mock_module",
            schema_import_name="mock_module",
            url_prefix="/api/products/",
        )
        yield blueprint
    finally:
        # Cleanup
        if "mock_module" in sys.modules:
            del sys.modules["mock_module"]


@pytest.fixture
def client(app: Flask, api: Api, product_blueprint: CRUDBlueprint) -> "FlaskClient":
    """Create test client with registered blueprint."""
    api.register_blueprint(product_blueprint)
    return app.test_client()


class TestCRUDIntegration:
    """Integration tests for CRUD operations."""

    def test_list_products_empty(self, client: "FlaskClient", app: Flask) -> None:
        """Test listing products when database is empty."""
        with app.app_context():
            response = client.get("/api/products/")
            assert response.status_code == 200
            data = response.get_json()
            assert isinstance(data, list)
            assert len(data) == 0

    def test_create_product(self, client: "FlaskClient", app: Flask, product_model: type[BaseModel]) -> None:
        """Test creating a new product."""
        with app.app_context():
            with product_model.bypass_perms():
                product_data = {
                    "name": "Test Product",
                    "description": "A test product",
                    "price": 29.99,
                    "in_stock": True,
                }
                response = client.post("/api/products/", json=product_data)
                # CRUD blueprint returns 200 for POST
                assert response.status_code == 201

                data = response.get_json()
                assert data["name"] == "Test Product"
                assert data["description"] == "A test product"
                assert data["price"] == 29.99
                assert data["in_stock"] is True
                assert "id" in data
                # ID is returned as string
                assert isinstance(data["id"], str)

    def test_get_product(self, client: "FlaskClient", app: Flask, product_model: type[BaseModel]) -> None:
        """Test retrieving a specific product."""
        with app.app_context():
            with product_model.bypass_perms():
                # Create a product first
                product = product_model(
                    name="Test Product",
                    description="A test product",
                    price=29.99,
                    in_stock=True,
                )
                db.session.add(product)
                db.session.commit()
                product_id = str(product.id)  # Convert to string for comparison

                # Retrieve it
                response = client.get(f"/api/products/{product_id}")
                assert response.status_code == 200

                data = response.get_json()
                # ID is returned as string in JSON
                assert data["id"] == product_id
                assert data["name"] == "Test Product"
                assert data["price"] == 29.99

    def test_update_product(self, client: "FlaskClient", app: Flask, product_model: type[BaseModel]) -> None:
        """Test updating a product."""
        with app.app_context():
            with product_model.bypass_perms():
                # Create a product first
                product = product_model(
                    name="Test Product",
                    description="A test product",
                    price=29.99,
                    in_stock=True,
                )
                db.session.add(product)
                db.session.commit()
                product_id = str(product.id)

                # Update it
                update_data = {"price": 39.99, "in_stock": False}
                response = client.patch(f"/api/products/{product_id}", json=update_data)
                assert response.status_code == 200

                data = response.get_json()
                assert data["id"] == product_id
                assert data["price"] == 39.99
                assert data["in_stock"] is False
                # Name should remain unchanged
                assert data["name"] == "Test Product"

    def test_delete_product(self, client: "FlaskClient", app: Flask, product_model: type[BaseModel]) -> None:
        """Test deleting a product."""
        with app.app_context():
            with product_model.bypass_perms():
                # Create a product first
                product = product_model(
                    name="Test Product",
                    description="A test product",
                    price=29.99,
                    in_stock=True,
                )
                db.session.add(product)
                db.session.commit()
                product_id = str(product.id)

                # Delete it
                response = client.delete(f"/api/products/{product_id}")
                assert response.status_code in [200, 204]  # Accept both

                # Verify it's gone - check in database
                deleted_product = db.session.get(product_model, uuid.UUID(product_id))
                assert deleted_product is None

    def test_list_multiple_products(self, client: "FlaskClient", app: Flask, product_model: type[BaseModel]) -> None:
        """Test listing multiple products."""
        with app.app_context():
            with product_model.bypass_perms():
                # Create multiple products
                products_data = [
                    {
                        "name": "Product 1",
                        "description": "First",
                        "price": 10.00,
                        "in_stock": True,
                    },
                    {
                        "name": "Product 2",
                        "description": "Second",
                        "price": 20.00,
                        "in_stock": True,
                    },
                    {
                        "name": "Product 3",
                        "description": "Third",
                        "price": 30.00,
                        "in_stock": False,
                    },
                ]

                for product_dict in products_data:
                    product = product_model(**product_dict)
                    db.session.add(product)
                db.session.commit()

                # List all products
                response = client.get("/api/products/")
                assert response.status_code == 200

                data = response.get_json()
                assert isinstance(data, list)
                assert len(data) == 3

    def test_filter_products(self, client: "FlaskClient", app: Flask, product_model: type[BaseModel]) -> None:
        """Test filtering products."""
        with app.app_context():
            with product_model.bypass_perms():
                # Create products with different attributes
                products_data = [
                    {
                        "name": "Product 1",
                        "description": "In stock",
                        "price": 10.00,
                        "in_stock": True,
                    },
                    {
                        "name": "Product 2",
                        "description": "In stock",
                        "price": 20.00,
                        "in_stock": True,
                    },
                    {
                        "name": "Product 3",
                        "description": "Out of stock",
                        "price": 30.00,
                        "in_stock": False,
                    },
                ]

                for product_dict in products_data:
                    product = product_model(**product_dict)
                    db.session.add(product)
                db.session.commit()

                # Filter for in-stock products
                response = client.get("/api/products/?in_stock=true")
                assert response.status_code == 200

                data = response.get_json()
                assert len(data) == 2
                assert all(p.get("in_stock") for p in data)

    def test_create_product_validation_error(self, client: "FlaskClient", app: Flask) -> None:
        """Test creating a product with validation errors."""
        with app.app_context():
            # Missing required fields
            product_data = {
                "description": "Missing name and price",
            }
            response = client.post("/api/products/", json=product_data)
            # Should return 422 for validation errors
            assert response.status_code == 422


class TestIndexPagination:
    """The index view is one implementation; only its decorator stack differs."""

    def _client(
        self,
        app: Flask,
        api: Api,
        product_model: type[BaseModel],
        *,
        default_page_size: int | None,
        max_page_size: int | None = None,
        order_by: Sequence[Any] | None = None,
    ) -> tuple["FlaskClient", str]:
        rand_str = uuid.uuid4().hex
        url_prefix = f"/api/paged_{rand_str}/"
        blueprint = CRUDBlueprint(
            f"paged_{rand_str}",
            __name__,
            model=product_model,
            schema=product_model.Schema,
            url_prefix=url_prefix,
            default_page_size=default_page_size,
            max_page_size=max_page_size,
            order_by=order_by,
        )
        api.register_blueprint(blueprint)

        # Inserted newest first: created_at order is the reverse of insertion order.
        start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        with app.app_context(), product_model.bypass_perms():
            for i in reversed(range(25)):
                product_model(name=f"Product {i:02d}", price=1.0 + i, created_at=start + dt.timedelta(minutes=i)).save()

        return app.test_client(), url_prefix

    def test_index_paginates_by_default_page_size(self, app: Flask, api: Api, product_model: type[BaseModel]) -> None:
        client, url = self._client(app, api, product_model, default_page_size=5)

        with app.app_context(), product_model.bypass_perms():
            response = client.get(url)
            assert response.status_code == 200
            assert len(response.get_json()) == 5
            assert json.loads(response.headers["X-Pagination"])["total"] == 25

            second_page = client.get(f"{url}?page=2&page_size=5")
            assert [p["name"] for p in second_page.get_json()] == [f"Product {i:02d}" for i in range(5, 10)]

    @pytest.mark.parametrize(
        ("max_page_size", "page_size", "status"),
        [(10, 10, 200), (10, 11, 422), (10, 0, 422), (None, 1000, 200), (None, 0, 200)],
    )
    def test_max_page_size(
        self,
        app: Flask,
        api: Api,
        product_model: type[BaseModel],
        max_page_size: int | None,
        page_size: int,
        status: int,
    ) -> None:
        client, url = self._client(app, api, product_model, default_page_size=5, max_page_size=max_page_size)

        with app.app_context(), product_model.bypass_perms():
            assert client.get(f"{url}?page_size={page_size}").status_code == status

    @pytest.mark.parametrize("default_page_size", [None, 0, 11])
    def test_max_page_size_refuses_a_default_outside_it(
        self, app: Flask, api: Api, product_model: type[BaseModel], default_page_size: int | None
    ) -> None:
        with pytest.raises(ValueError, match="max_page_size"):
            self._client(app, api, product_model, default_page_size=default_page_size, max_page_size=10)

    def test_index_order_by_overrides_default_order(self, app: Flask, api: Api, product_model: type[BaseModel]) -> None:
        client, url = self._client(
            app,
            api,
            product_model,
            default_page_size=5,
            order_by=[product_model.price.desc()],
        )

        with app.app_context(), product_model.bypass_perms():
            second_page = client.get(f"{url}?page=2&page_size=5")
            assert [p["name"] for p in second_page.get_json()] == [f"Product {i:02d}" for i in range(19, 14, -1)]

    def test_index_without_pagination_returns_every_row(
        self, app: Flask, api: Api, product_model: type[BaseModel]
    ) -> None:
        """default_page_size=None drops the paginate decorator: no limit, no header."""
        client, url = self._client(app, api, product_model, default_page_size=None)

        with app.app_context(), product_model.bypass_perms():
            response = client.get(url)
            assert response.status_code == 200
            assert len(response.get_json()) == 25
            assert "X-Pagination" not in response.headers

    def test_index_without_pagination_ignores_page_params(
        self, app: Flask, api: Api, product_model: type[BaseModel]
    ) -> None:
        """page/page_size come from the filter schema, so they are accepted but inert."""
        client, url = self._client(app, api, product_model, default_page_size=None)

        with app.app_context(), product_model.bypass_perms():
            response = client.get(f"{url}?page=2&page_size=5")
            assert response.status_code == 200
            assert len(response.get_json()) == 25


@pytest.fixture(scope="module", autouse=True)
def _module_cleanup() -> Iterator[None]:
    """Clean up default models at module boundaries to prevent registry pollution."""
    yield
    # Clear registry
    from flask_more_smorest.perms import clear_registration

    clear_registration()
    # Clear metadata
    db.metadata.clear()
    # Clear SQLAlchemy mappers and declarative registry

    with contextlib.suppress(Exception):
        import sqlalchemy as sa

        sa.orm.clear_mappers()
        if hasattr(db.Model, "_decl_class_registry"):
            db.Model._decl_class_registry.clear()
