"""Schema generation for SQLAlchemy models.

This module provides BaseSchema for Marshmallow schemas with automatic
view_args injection and schema generation utilities.
"""

from __future__ import annotations

import enum
import functools
from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast

import sqlalchemy as sa
from flask import request
from marshmallow import EXCLUDE, Schema, ValidationError, fields, missing, pre_load, validate
from marshmallow_sqlalchemy import ModelConverter, SQLAlchemyAutoSchema, SQLAlchemyAutoSchemaOpts

if TYPE_CHECKING:
    from sqlalchemy.orm.properties import ColumnProperty

    # Type alias for SQLAlchemy column or relationship property
    PropertyOrColumn = ColumnProperty[Any] | Any


class SafeStr(fields.String):
    """String that refuses NUL characters, which PostgreSQL cannot store."""

    def _deserialize(self, value: Any, attr: str | None, data: Mapping[str, Any] | None, **kwargs: Any) -> str:
        result = super()._deserialize(value, attr, data, **kwargs)
        if "\x00" in result:
            raise ValidationError("NUL characters are not allowed.")
        return result


class SchemaExcludeConverter(ModelConverter):
    """Neither accept nor return the columns a model names in ``__schema_exclude__``."""

    def property2field(self, prop: Any, **kwargs: Any) -> Any:
        if prop.key in getattr(prop.parent.class_, "__schema_exclude__", ()):
            # Both: never dumped, and a client cannot set it (a sent hash would skip the old-password rule).
            kwargs.setdefault("load_only", True)
            kwargs.setdefault("dump_only", True)
        return super().property2field(prop, **kwargs)

    def _add_column_kwargs(self, kwargs: dict[str, Any], column: Any) -> None:
        super()._add_column_kwargs(kwargs, column)
        if getattr(column.type, "enum_class", None) is not None:
            # marshmallow-sqlalchemy before 1.6 (the last for marshmallow 3) limits the length of an
            # enum value, and loading one then raises TypeError.
            kwargs["validate"] = [v for v in kwargs.get("validate", []) if not isinstance(v, validate.Length)]


class BaseSchemaOpts(SQLAlchemyAutoSchemaOpts):
    """Use SchemaExcludeConverter in schemas whose own ``class Meta`` names no converter."""

    def __init__(self, meta: Any, *args: Any, **kwargs: Any) -> None:
        super().__init__(meta, *args, **kwargs)
        self.model_converter = getattr(meta, "model_converter", SchemaExcludeConverter)


class BaseSchema(SQLAlchemyAutoSchema[Any]):
    """Base schema for all Marshmallow schemas.

    This schema extends SQLAlchemyAutoSchema with automatic view_args
    injection for URL parameters and adds an is_writable field for
    permission checking.

    Attributes:
        is_writable: Read-only boolean field indicating if current user
                     can write to the resource

    Example:
        >>> class ArticleSchema(BaseSchema):
        ...     class Meta:
        ...         model = Article
        ...         include_relationships = True
    """

    OPTIONS_CLASS = BaseSchemaOpts

    is_writable = fields.Boolean(dump_only=True)

    @pre_load
    def pre_load(self, data: dict[str, str | int | float | bool], **kwargs: Any) -> dict[str, str | int | float | bool]:
        """Pre-load hook to handle UUID conversion and view_args injection.

        Automatically injects URL parameters from Flask's request.view_args
        into the data being loaded, allowing schemas to access route parameters.

        Args:
            data: The input data dictionary
            **kwargs: Additional keyword arguments from Marshmallow

        Returns:
            The modified data dictionary with view_args injected

        Example:
            Given a route `/articles/<uuid:article_id>` and a schema field
            `article_id`, the article_id from the URL will be automatically
            injected into the data if not already present.
        """

        if request and (args := request.view_args):
            for view_arg, val in args.items():
                if view_arg not in self.fields or self.fields[view_arg].dump_only or data.get(view_arg) is not None:
                    continue
                # TODO: Consider restricting automatic injection to fields marked as required.
                #       This would ensure that only mandatory identifiers (for example, IDs coming
                #       from the URL path) are populated from view_args, while optional fields
                #       remain controlled by the client payload. Changing this behavior could
                #       affect how partial updates are interpreted and may reduce surprising
                #       cases where non-required fields are implicitly filled from the route.
                data[view_arg] = val

        return data


class BaseModelConverter(SchemaExcludeConverter):
    """Model converter for SQLAlchemy models with enhanced relationship handling.

    This converter extends marshmallow_sqlalchemy's ModelConverter to provide
    better handling of relationships, particularly around nullable constraints
    and dump_only settings.
    """

    SQLA_TYPE_MAPPING = ModelConverter.SQLA_TYPE_MAPPING | dict.fromkeys(
        (sa.String, sa.Text, sa.Unicode, sa.UnicodeText), SafeStr
    )

    def property2field(self, prop: Any, **kwargs: Any) -> Any:
        """Convert a property to a field, with to-many relationships read-only.

        The base class applies ``_add_relationship_kwargs`` to the items only, not to the
        list around them, so clients could move existing rows from one parent to another.
        Declare ``auto_field(dump_only=False)`` in a schema to make one writable.
        """
        if getattr(prop, "uselist", False):
            kwargs.setdefault("dump_only", True)
        return super().property2field(prop, **kwargs)

    def _add_relationship_kwargs(self, kwargs: dict[str, Any], prop: PropertyOrColumn) -> None:
        """Add keyword arguments to kwargs (in-place) based on the relationship property.

        This method determines the required/allow_none behavior based on the
        relationship's foreign key constraints and direction.

        Copied and adapted from marshmallow_sqlalchemy.convert.ModelConverter.

        Args:
            kwargs: Dictionary to update with relationship field configuration
            prop: SQLAlchemy relationship property to analyze
        """
        required = False
        allow_none = True
        for pair in prop.local_remote_pairs:
            if not pair[0].nullable and (prop.uselist is True or self.DIRECTION_MAPPING[prop.direction.name] is False):
                allow_none = False
                # Do not make required if a default is provided:
                if not pair[0].default and not pair[0].server_default:
                    required = True
        # NOTE: always set dump_only to True for relationships (can be overriden in schema)
        kwargs.update({"allow_none": allow_none, "required": required, "dump_only": True})


class ReadableNested(fields.Nested):
    """Nested related object(s); rows the caller may not read are left out (to-one: null)."""

    def _serialize(self, nested_obj: Any, attr: str | None, obj: Any, **kwargs: Any) -> Any:
        def readable(row: Any) -> bool:
            return not hasattr(row, "can_read") or row.can_read()

        if nested_obj is not None:
            if self.many:
                nested_obj = [row for row in nested_obj if readable(row)]
            elif not readable(nested_obj):
                return None
        return super()._serialize(nested_obj, attr, obj, **kwargs)


def _server_set_names(model_cls: type) -> list[str]:
    """Server-set columns the library defines: a project's own column of the same name stays writable."""
    library = [c for c in model_cls.__mro__ if c.__module__.startswith("flask_more_smorest.")]
    return [n for n in ("deleted_at", "last_login_at", "email_verified_at") if any(n in vars(c) for c in library)]


def _column_schema(model_cls: type, db_session: Any, attrs: dict[str, Any]) -> type[BaseSchema]:
    """Auto schema of the model's columns, plus the fields in `attrs`."""
    meta = {
        "model": model_cls,
        "include_relationships": False,
        "include_fk": True,
        "load_instance": True,
        "sqla_session": db_session,
        "model_converter": BaseModelConverter,
        "dump_only": ("id", "created_at", "updated_at", *_server_set_names(model_cls)),
    }
    return type(f"{model_cls.__name__}AutoSchema", (BaseSchema,), {**attrs, "Meta": type("Meta", (object,), meta)})


@functools.cache
def _nested_schema(model_cls: Any) -> type[Schema]:
    """Schema of a nested object: columns only."""
    from ..perms.models.abstract_user import AbstractUser
    from .database import db

    if getattr(model_cls, "__schema_relationships__", ()):
        read = crud_schemas(_column_schema(model_cls, db.session, {}))[0]
    else:
        read = crud_schemas(model_cls.Schema)[0]
        # The user's own Read schema is hand-written and already takes the name <Name>Read.
        if not issubclass(model_cls, AbstractUser):
            return read
    return type(f"{model_cls.__name__}NestedSchema", (read,), {})


def create_model_schema(model_cls: type, *, db_session: Any = None) -> type[BaseSchema]:
    """Create a Marshmallow schema for a SQLAlchemy model class.

    This function generates a schema class with sensible defaults for
    CRUD operations: columns, plus the relationships the model names in
    ``__schema_relationships__`` (read-only, one level deep).

    Args:
        model_cls: SQLAlchemy model class to generate schema for
        db_session: SQLAlchemy session to use (if None, uses model_cls's session)

    Returns:
        Generated BaseSchema subclass for the model

    Example:
        >>> from flask_more_smorest.sqla import BaseModel
        >>> class Article(BaseModel):
        ...     title: Mapped[str] = mapped_column(sa.String(200))
        >>>
        >>> ArticleSchema = create_model_schema(Article)
        >>> schema = ArticleSchema()
    """
    from .database import db

    if db_session is None:
        db_session = db.session

    nested: dict[str, Any] = {}
    for name in getattr(model_cls, "__schema_relationships__", ()):
        rel = sa.inspect(model_cls).relationships[name]
        nested[name] = ReadableNested(
            _nested_schema(rel.mapper.class_), many=rel.uselist, dump_only=True, allow_none=not rel.uselist
        )
    return _column_schema(model_cls, db_session, nested)


class DropReadOnly:
    """Ignore the read-only names of the Read schema in a write body, so a GET body can be sent back."""

    read_only_keys: ClassVar[frozenset[str]] = frozenset()

    @pre_load
    def drop_read_only(self, data: Any, **kwargs: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        return {k: v for k, v in data.items() if k not in self.read_only_keys}


def _drop_doc_default(field_obj: Any) -> None:
    # A `default` in the metadata documents what a create stores: wrong on Read and Update.
    field_obj.metadata = {k: v for k, v in field_obj.metadata.items() if k != "default"}


def _require(schema: Schema, field_name: str, field_obj: Any) -> None:
    field_obj.required = True
    field_obj.validators = []  # a Read schema never loads: keep input limits out of the document
    if isinstance(field_obj, fields.List):
        field_obj.inner.validators = []
    _drop_doc_default(field_obj)
    _mark_decimal(field_obj, "read")


def _mark_decimal(field_obj: Any, side: str) -> None:
    # Read by the OpenAPI converter of `Api`: a Decimal is sent as a string and accepted as number or string.
    if isinstance(field_obj, fields.Decimal):
        field_obj.metadata = {**field_obj.metadata, "decimal_side": side}


def _document_create(schema: Schema, field_name: str, field_obj: Any) -> None:
    """Document the scalar column default; the column itself still applies it."""
    _mark_decimal(field_obj, "write")
    model = getattr(getattr(schema, "opts", None), "model", None)
    if model is None:
        return
    column = sa.inspect(model).columns.get(field_obj.attribute or field_name)
    default = getattr(column, "default", None)
    if default is None or not default.is_scalar:
        return
    value = default.arg
    if isinstance(value, enum.Enum):
        value = value.name
    elif isinstance(value, Decimal):
        value = str(value)
    if isinstance(value, str | int | float):
        field_obj.metadata = {"default": value, **field_obj.metadata}


def _optional(schema: Schema, field_name: str, field_obj: Any) -> None:
    field_obj.required = False
    field_obj.load_default = missing  # a default would overwrite the stored value on PATCH
    _drop_doc_default(field_obj)


def _derive(name: str, bases: tuple[type, ...], meta: dict[str, Any], hook: Any = None, **attrs: Any) -> type[Schema]:
    """Subclass a schema with extra Meta options and an extra on_bind_field step."""
    parent = next(b for b in bases if issubclass(b, Schema))
    attrs["Meta"] = type("Meta", (getattr(parent, "Meta", object),), meta)
    if hook is not None:

        def on_bind_field(self: Schema, field_name: str, field_obj: Any) -> None:
            parent.on_bind_field(self, field_name, field_obj)
            hook(self, field_name, field_obj)

        attrs["on_bind_field"] = on_bind_field
    return cast("type[Schema]", type(name, bases, attrs))


@functools.cache
def crud_schemas(base: type[Schema]) -> tuple[type[Schema], type[Schema], type[Schema]]:
    """Derive the Read, Create and Update schemas of a resource from its one schema."""
    stem = base.__name__.removesuffix("Schema").removesuffix("Auto").removesuffix("Read")
    declared = base().fields
    excluded = tuple(getattr(getattr(base, "Meta", object), "exclude", ()))
    write_only = tuple(n for n, f in declared.items() if f.load_only)
    read_only = tuple(n for n, f in declared.items() if f.dump_only)
    update_only = tuple(n for n, f in declared.items() if f.metadata.get("update_only"))

    # unknown=EXCLUDE only keeps `additionalProperties` out of the document.
    read_meta = {"exclude": (*excluded, *write_only), "unknown": EXCLUDE}
    read = _derive(f"{stem}ReadSchema", (base,), read_meta, _require)
    create = _derive(
        f"{stem}CreateSchema",
        (DropReadOnly, base),
        {"exclude": (*excluded, *read_only, *update_only)},
        _document_create,
        # A name both read-only and write-only is not in Read: it stays unknown and is refused.
        read_only_keys=frozenset(f.data_key or n for n, f in declared.items() if f.dump_only and not f.load_only),
    )
    update = _derive(
        f"{stem}UpdateSchema", (create,), {"exclude": (*excluded, *read_only), "load_instance": False}, _optional
    )
    return read, create, update
