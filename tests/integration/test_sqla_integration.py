"""Integration tests for SQLAlchemy integration.

This module tests the BaseModel, database initialization, and migration utilities.
"""

import contextlib
import copy
import pickle
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata, produce_migrations, render_python_code
from alembic.migration import MigrationContext
from flask import Flask
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.schema import CreateTable

from flask_more_smorest import BaseModel, SoftDeleteMixin, UTCDateTime, db, init_db

if TYPE_CHECKING:
    Product = BaseModel  # pyright: ignore[reportAssignmentType]
else:
    Product = cast(type[BaseModel], None)


@pytest.fixture(scope="module", autouse=True)
def _reset_registry() -> Iterator[None]:
    from flask_more_smorest.perms import clear_registration

    clear_registration()
    db.metadata.clear()

    global Product

    class Product(BaseModel):
        """A simple product model for testing."""

        __module__ = __name__

        name = db.Column(db.String(100), nullable=False)
        description = db.Column(db.String(500))
        count = db.Column(db.Integer, default=0)

    yield

    # Clear registry
    clear_registration()
    # Clear metadata
    db.metadata.clear()
    # Clear SQLAlchemy mappers
    with contextlib.suppress(Exception):
        import sqlalchemy as sa

        sa.orm.clear_mappers()
    # Unload user_schemas module - critical for preventing schema caching pollution
    import sys

    if "flask_more_smorest.perms.user_schemas" in sys.modules:
        del sys.modules["flask_more_smorest.perms.user_schemas"]


@pytest.fixture
def app() -> Flask:
    """Create a Flask application for testing."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    # Note: We don't call init_fms() here because these tests only use the Product model
    # which extends BaseModel directly. Calling init_fms() would load default models
    # and pollute the registry for subsequent test modules.

    # Initialize database
    init_db(app)

    return app


@pytest.fixture
def test_model(app: Flask) -> type[Product]:
    """Create a test model class."""

    rand_str = uuid.uuid4().hex
    class_name = f"Product_{rand_str}"

    TestItem = type(
        class_name,
        (Product,),
        {
            "__module__": __name__,
        },
    )

    with app.app_context():
        db.create_all()

    return TestItem


class TestBaseModelIntegration:
    """Integration tests for BaseModel."""

    def test_base_model_has_id(self, app: Flask, test_model: type[BaseModel]) -> None:
        """Test that BaseModel instances have UUIDs."""
        with app.app_context():
            item = test_model(name="Test Item", count=5)
            db.session.add(item)
            db.session.commit()

            assert item.id is not None
            assert isinstance(item.id, uuid.UUID)

    def test_base_model_has_timestamps(self, app: Flask, test_model: type[BaseModel]) -> None:
        """Test that BaseModel instances have created_at and updated_at timestamps."""
        with app.app_context():
            item = test_model(name="Test Item", count=5)
            db.session.add(item)
            db.session.commit()

            assert item.created_at is not None
            assert isinstance(item.created_at, datetime)
            assert item.updated_at is not None
            assert isinstance(item.updated_at, datetime)

    def test_timestamps_read_back_as_utc(self, app: Flask, test_model: type[BaseModel]) -> None:
        """Timestamps read from a database without time zones are aware UTC values."""
        with app.app_context():
            item = test_model(name="Test Item")
            item.save()
            db.session.expire(item)

            assert item.created_at.tzinfo is not None
            data = cast(dict[str, Any], test_model.Schema().dump(item))
            assert data["created_at"].endswith("+00:00")

    def test_base_model_save_method(self, app: Flask, test_model: type[Product]) -> None:
        """Test the save convenience method."""
        with app.app_context():
            item = test_model(name="Test Item", count=5)
            item.save()

            # Item should be persisted
            assert item.id is not None
            retrieved = db.session.get(test_model, item.id)
            assert retrieved is not None
            assert retrieved.name == "Test Item"

    def test_base_model_update_method(self, app: Flask, test_model: type[Product]) -> None:
        """Test the update convenience method."""
        with app.app_context():
            item = test_model(name="Original Name", count=5)
            item.save()
            original_updated_at = item.updated_at

            # Update the item
            item.update(name="Updated Name", count=10)

            assert item.name == "Updated Name"
            assert item.count == 10
            # updated_at should be newer
            assert item.updated_at >= original_updated_at

    def test_base_model_delete_method(self, app: Flask, test_model: type[Product]) -> None:
        """Test the delete method."""
        with app.app_context():
            item = test_model(name="Test Item", count=5)
            item.save()
            item_id = item.id

            # Delete the item
            item.delete()

            # Item should be gone
            retrieved = db.session.get(test_model, item_id)
            assert retrieved is None

    def test_base_model_get_method(self, app: Flask, test_model: type[Product]) -> None:
        """Test the get class method."""
        with app.app_context():
            item = test_model(name="Test Item", count=5)
            item.save()
            item_id = item.id

            # Retrieve using get method
            retrieved = test_model.get(item_id)
            assert retrieved is not None
            assert retrieved.id == item_id
            assert retrieved.name == "Test Item"

    def test_base_model_get_or_404_success(self, app: Flask, test_model: type[Product]) -> None:
        """Test get_or_404 with existing item."""
        with app.app_context():
            item = test_model(name="Test Item", count=5)
            item.save()
            item_id = item.id

            # Should retrieve successfully
            retrieved = test_model.get_or_404(item_id)
            assert retrieved.id == item_id

    def test_base_model_get_or_404_not_found(self, app: Flask, test_model: type[Product]) -> None:
        """Test get_or_404 with non-existent item."""
        from flask_more_smorest.error.exceptions import NotFoundError

        with app.app_context():
            non_existent_id = uuid.uuid4()

            # Should raise NotFoundError
            with pytest.raises(NotFoundError):
                test_model.get_or_404(non_existent_id)

    def test_base_model_get_by_method(self, app: Flask, test_model: type[Product]) -> None:
        """Test the get_by method for filtering."""
        with app.app_context():
            item1 = test_model(name="Item One", count=1)
            item2 = test_model(name="Item Two", count=2)
            item1.save()
            item2.save()

            # Find by name
            result = test_model.get_by(name="Item One")
            assert result is not None
            assert result.name == "Item One"

            # Find by count
            result = test_model.get_by(count=2)
            assert result is not None
            assert result.name == "Item Two"

    def test_base_model_get_by_or_404(self, app: Flask, test_model: type[Product]) -> None:
        """Test get_by_or_404 method."""
        from flask_more_smorest.error.exceptions import NotFoundError

        with app.app_context():
            item = test_model(name="Test Item", count=5)
            item.save()

            # Should retrieve successfully
            retrieved = test_model.get_by_or_404(name="Test Item")
            assert retrieved.name == "Test Item"

            # Should raise NotFoundError
            with pytest.raises(NotFoundError):
                test_model.get_by_or_404(name="Non-existent")

    def test_base_model_schema_generation(self, app: Flask, test_model: type[Product]) -> None:
        """Test that BaseModel generates a Schema class."""
        with app.app_context():
            schema_class = test_model.Schema
            assert schema_class is not None

            schema = schema_class()
            assert "id" in schema.fields
            assert "created_at" in schema.fields
            assert "updated_at" in schema.fields
            assert "name" in schema.fields
            assert "is_writable" in schema.fields


class TestDatabaseInitialization:
    """Tests for database initialization."""

    def test_init_db_creates_tables(self) -> None:
        """Test that init_db creates database tables."""
        app = Flask(__name__)
        app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"

        init_db(app)

        # Database should be initialized - check that we can create tables
        with app.app_context():
            # Should be able to create tables without error
            db.create_all()
            # No exception means success
            assert True

    def test_db_is_flask_sqlalchemy_instance(self, app: Flask) -> None:
        """Test that db is a Flask-SQLAlchemy instance."""
        from flask_sqlalchemy import SQLAlchemy

        assert isinstance(db, SQLAlchemy)

    def test_functional_index_on_tableless_column_is_kept(self, app: Flask) -> None:
        """The stale-index cleanup of BaseModelMeta must not drop an index over sa.column()."""

        class Labelled(BaseModel):
            label = db.Column(db.String(50))
            __table_args__ = (sa.Index("ix_labelled_lower_label", sa.func.lower(sa.column("label"))),)

        assert {ix.name for ix in Labelled.__table__.indexes} == {
            "ix_labelled_created_at",
            "ix_labelled_lower_label",
        }

    def test_multiple_models_can_be_created(self, app: Flask) -> None:
        """Test creating multiple model classes."""

        class Model1(BaseModel):
            field1 = db.Column(db.String(50))

            def _can_read(self, user: Any) -> bool:
                return True

            def _can_write(self, user: Any) -> bool:
                return True

            def _can_create(self, user: Any) -> bool:
                return True

        class Model2(BaseModel):
            field2 = db.Column(db.Integer)

            def _can_read(self, user: Any) -> bool:
                return True

            def _can_write(self, user: Any) -> bool:
                return True

            def _can_create(self, user: Any) -> bool:
                return True

        with app.app_context():
            db.create_all()

            with Model1.bypass_perms(), Model2.bypass_perms():
                # Both models should work
                item1 = Model1(field1="test")
                item1.save()

                item2 = Model2(field2=42)
                item2.save()

                assert item1.id is not None
                assert item2.id is not None


def _pickle_round_trip(value: object) -> object:
    return pickle.loads(pickle.dumps(value))  # noqa: S301


class TestUTCDateTime:
    """Tests for the UTCDateTime column type."""

    @pytest.mark.parametrize(
        "value",
        [
            datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=2))),
            datetime(2026, 1, 1, 10),
        ],
    )
    def test_bind_and_result_are_utc(self, value: datetime) -> None:
        column_type = UTCDateTime()
        expected = datetime(2026, 1, 1, 10, tzinfo=UTC)

        for bound in (
            column_type.process_bind_param(value, postgresql.dialect()),
            column_type.process_result_value(value, sqlite.dialect()),
        ):
            assert bound == expected
            assert bound is not None
            assert bound.utcoffset() == timedelta(0)
        # MySQL gets no offset: the server would shift it to the session time zone.
        assert column_type.process_bind_param(value, mysql.dialect()) == datetime(2026, 1, 1, 10)

    def test_non_datetime_values_pass_through(self) -> None:
        column_type = UTCDateTime()

        assert column_type.process_bind_param(None, sqlite.dialect()) is None
        assert column_type.process_result_value(None, sqlite.dialect()) is None
        assert column_type.process_bind_param(date(2026, 1, 1), sqlite.dialect()) == date(2026, 1, 1)

    def test_compared_values_keep_their_own_type(self) -> None:
        column = sa.column("t", UTCDateTime())

        assert isinstance((column - timedelta(days=1)).right.type, sa.Interval)
        assert isinstance((column > datetime(2026, 1, 1)).right.type, UTCDateTime)

    @pytest.mark.parametrize("clone", [copy.deepcopy, _pickle_round_trip])
    def test_type_can_be_copied_and_pickled(self, clone: Any) -> None:
        cloned = clone(UTCDateTime())

        assert isinstance(cloned, UTCDateTime)
        assert repr(cloned) == "DateTime(timezone=True)"

    def test_alembic_sees_plain_datetime(self, app: Flask) -> None:
        """Without render_item, migrations need no extra import."""

        class Removable(SoftDeleteMixin, BaseModel):
            __module__ = __name__

        metadata = sa.MetaData()
        table = cast(sa.Table, Removable.__table__).to_metadata(metadata)
        plain_metadata = sa.MetaData()
        plain = table.to_metadata(plain_metadata)
        columns = ("created_at", "updated_at", "deleted_at")
        for name in columns:
            plain.c[name].type = sa.DateTime(timezone=True)

        # MySQL differs on purpose: DATETIME(6).
        for dialect in (postgresql.dialect(), sqlite.dialect()):
            assert str(CreateTable(table).compile(dialect=dialect)) == str(CreateTable(plain).compile(dialect=dialect))

        engine = sa.create_engine("sqlite://")
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            operations = produce_migrations(context, metadata).upgrade_ops
            assert operations is not None
            code = render_python_code(operations)
            plain_metadata.create_all(connection)

            assert compare_metadata(context, metadata) == []

        for name in columns:
            assert f"sa.Column('{name}', sa.DateTime(timezone=True)" in code
        assert "UTCDateTime" not in code
