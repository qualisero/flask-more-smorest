"""Tables, column types and database defaults shared with more-fastapi."""

from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.engine import Dialect
from sqlalchemy.schema import CreateTable

from flask_more_smorest import alembic_render_item
from flask_more_smorest.perms import AbstractUser, AbstractUserRole
from flask_more_smorest.sqla import UTCDateTime
from flask_more_smorest.sqla.base_model import _UtcNow


# Concrete models are imported inside the tests: conftest unloads their modules after each test module.
def test_user_table_is_users() -> None:
    from flask_more_smorest.perms.models.user import User

    assert AbstractUser.__tablename__ == "users"
    assert User.__tablename__ == "users"
    assert {fk.target_fullname for fk in AbstractUserRole.user_id.column.foreign_keys} == {"users.id"}


def test_email_length_255() -> None:
    assert AbstractUser.email.column.type.length == 255


def test_mysql_datetime_has_microseconds() -> None:
    table = sa.Table("t", sa.MetaData(), sa.Column("at", UTCDateTime()))
    assert "DATETIME(6)" in str(CreateTable(table).compile(dialect=mysql.dialect()))


@pytest.mark.parametrize(
    ("dialect", "expected"),
    [
        (postgresql.dialect(), "CURRENT_TIMESTAMP"),
        (mysql.dialect(), "(UTC_TIMESTAMP(6))"),
        (sqlite.dialect(), "(strftime('%Y-%m-%d %H:%M:%f', 'now') || '000')"),
    ],
)
def test_server_default_per_dialect(dialect: Dialect, expected: str) -> None:
    assert str(_UtcNow().compile(dialect=dialect)) == expected


def test_alembic_render_item_renders_utc_datetime() -> None:
    context = SimpleNamespace(imports=set())
    assert alembic_render_item("type", UTCDateTime(), context) == "flask_more_smorest.sqla.UTCDateTime()"
    assert context.imports == {"import flask_more_smorest.sqla"}
    assert alembic_render_item("type", sa.String(), context) is False


def test_role_unique_constraint() -> None:
    from flask_more_smorest.perms.models.role import UserRole

    constraints = [c for c in UserRole.__table__.constraints if isinstance(c, sa.UniqueConstraint)]
    assert [{col.name for col in c.columns} for c in constraints] == [{"user_id", "role", "domain_id"}]
