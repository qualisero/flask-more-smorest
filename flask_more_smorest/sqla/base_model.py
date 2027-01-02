"""Base model for SQLAlchemy models with automatic schema generation.

This module provides BaseModel, a base class for all SQLAlchemy models
that includes automatic Marshmallow schema generation and common CRUD operations.
"""

import datetime as dt
import inspect
import uuid
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Self, cast

import sqlalchemy as sa
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import (
    DeclarativeMeta,
    Mapped,
    MapperProperty,
    Session,
    class_mapper,
    make_transient,
    mapped_column,
)
from sqlalchemy.orm.state import InstanceState
from sqlalchemy.sql.base import ExecutableOption
from sqlalchemy.sql.expression import FunctionElement

from ..error.exceptions import NotFoundError
from .database import UTCDateTime, db, utcnow
from .schema import BaseSchema, create_model_schema

type PropertyOrColumn = MapperProperty[Any] | sa.Column[Any]


class _UtcNow(FunctionElement[dt.datetime]):
    """Server-side "now" in UTC, whatever the session time zone."""

    type = sa.DateTime()
    inherit_cache = True


@compiles(_UtcNow)
def _utc_now_default(element: _UtcNow, compiler: Any, **kw: Any) -> str:
    return "CURRENT_TIMESTAMP"


@compiles(_UtcNow, "mysql")
@compiles(_UtcNow, "mariadb")
def _utc_now_mysql(element: _UtcNow, compiler: Any, **kw: Any) -> str:
    return "(UTC_TIMESTAMP(6))"


@compiles(_UtcNow, "sqlite")
def _utc_now_sqlite(element: _UtcNow, compiler: Any, **kw: Any) -> str:
    # Microseconds padded to the format SQLAlchemy stores, so that text comparison orders correctly.
    return "(strftime('%Y-%m-%d %H:%M:%f', 'now') || '000')"


class BaseModelMeta(DeclarativeMeta):
    """Metaclass for BaseModel that provides automatic schema generation.

    This metaclass automatically generates a Marshmallow schema for each
    model class, with proper configuration for relationships, foreign keys,
    and dump-only fields.
    """

    def _set_schema_cls(cls) -> type[BaseSchema]:
        """Dynamically generate the Schema class for the model.

        Uses the create_model_schema utility from the schema module.

        Returns:
            The generated schema class for this model
        """
        schema_cls = create_model_schema(cls)
        # Cache it so it doesn't regenerate
        cls.Schema = schema_cls

        return schema_cls

    def __getattr__(cls, name: str) -> Any:
        """Get attribute with lazy schema generation.

        Args:
            name: Attribute name to retrieve

        Returns:
            The schema class if name is 'Schema', otherwise raises AttributeError

        Raises:
            AttributeError: If the attribute doesn't exist
        """
        if name == "Schema" and hasattr(cls, "__table__"):
            # Generate the schema class dynamically, to ensure models are fully generated
            # (avoid issues with circular imports in Models)
            return cls._set_schema_cls()

        raise AttributeError(f"type object '{cls.__name__}' has no attribute '{name}'")

    def __init__(cls, name: str, bases: tuple[type, ...], attrs: dict[str, object]) -> None:
        """Initialize the metaclass.

        Args:
            name: Name of the class being created
            bases: Tuple of base classes
            attrs: Dictionary of class attributes
        """
        # A model redefining a table (extend_existing) replaces its columns, but SQLAlchemy
        # keeps the index=True index of each replaced column: create_all would emit it twice.
        table = cls.__dict__.get("__table__")
        if table is not None:
            # Only columns this table once held count: a functional index may reference a
            # tableless sa.column(), which is never in table.c.
            table.indexes -= {
                ix
                for ix in table.indexes
                if any(c.table is table and not table.c.contains_column(c) for c in ix.columns)
            }


class BaseModel(db.Model, metaclass=BaseModelMeta):
    """Base model for all application models.

    This base class provides:
    - Automatic UUID primary key generation
    - Automatic created_at and updated_at timestamps
    - Automatic Marshmallow schema generation via Model.Schema
    - Common CRUD operations (get, save, update, delete)
    - Lifecycle hooks (on_before_create, on_after_create, etc.)

    All models should inherit from this class to get these features.

    Attributes:
        id: UUID primary key (automatically generated)
        created_at: Timestamp of creation
        updated_at: Timestamp of last update
        Schema: Auto-generated Marshmallow schema class

    Example:
        >>> class Article(BaseModel):
        ...     title: Mapped[str] = mapped_column(sa.String(200))
        ...     content: Mapped[str] = mapped_column(sa.Text)
        ...
        >>> # Use auto-generated schema
        >>> article_bp = CRUDBlueprint(
        ...     'articles', __name__,
        ...     model=Article,
        ...     schema=Article.Schema  # No need to define custom schema
        ... )
    """

    __abstract__ = True

    if TYPE_CHECKING:

        class Schema(BaseSchema):
            pass

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
        sort_order=-10,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        server_default=_UtcNow(),
        index=True,  # CRUD INDEX routes order by created_at
        sort_order=10,
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        server_default=_UtcNow(),
        onupdate=utcnow,
        sort_order=11,
    )

    def __init__(self, **kwargs: object) -> None:
        """Initialize the model.

        Args:
            **kwargs: Field values to initialize the model with

        Raises:
            RuntimeError: If database session is not active
        """
        try:
            # Accessing the session is the check: it raises when init_db was not run.
            _ = db.session
        except RuntimeError as exc:  # Raised if init_db/app context not configured
            raise RuntimeError("In order to use BaseModel, you must import init_db from sqla and run it.") from exc

        super().__init__(**kwargs)

    # @cached_property
    @property
    def is_writable(self) -> bool:
        """Return whether the instance is writable.

        BaseModel does not enforce permissions, so instances are
        considered writable by default. Permission-aware subclasses
        can override this property.
        """
        return True

    @classmethod
    def _to_uuid(cls, value: str | uuid.UUID) -> uuid.UUID:
        """Convert string or UUID value to UUID object.

        Args:
            value: String representation or UUID object

        Returns:
            UUID object

        Raises:
            TypeError: If value is not a valid UUID string or UUID object
        """
        if isinstance(value, str):
            try:
                return uuid.UUID(value)
            except ValueError:
                raise TypeError(f"ID must be a valid UUID string, not {value}")
        if not isinstance(value, uuid.UUID):
            raise TypeError(f"ID must be a string or UUID, not {type(value)}")
        return value

    @classmethod
    def _normalize_uuid_fields(
        cls, fields: dict[str, str | int | uuid.UUID | bool | None]
    ) -> dict[str, str | int | uuid.UUID | bool | None]:
        """Convert UUID string fields to UUID objects based on column types.

        Args:
            fields: Dictionary of field names and values

        Returns:
            Dictionary with UUID strings converted to UUID objects
        """
        normalized = fields.copy()
        for key, val in fields.items():
            col = class_mapper(cls).columns[key]
            if isinstance(col.type, sa.types.Uuid) and val is not None:
                if not isinstance(val, (str, uuid.UUID)):
                    raise TypeError(f"Expected str or UUID for field {key}, got {type(val)}")
                normalized[key] = cls._to_uuid(val)
        return normalized

    @classmethod
    def get_by(
        cls,
        *,
        session: Session | None = None,
        options: Sequence[ExecutableOption] = (),
        **kwargs: str | int | uuid.UUID | bool | None,
    ) -> Self | None:
        """Get resource by field values.

        Converts UUID strings to UUID objects automatically for UUID columns.

        Args:
            options: Loader options for the query, e.g. selectinload()
            **kwargs: Field name and value pairs to filter by

        Returns:
            The matching model instance, or None if not found

        Raises:
            TypeError: If ID is not a valid UUID string or UUID object

        Example:
            >>> user = User.get_by(email='test@example.com')
            >>> article = Article.get_by(id='123e4567-e89b-12d3-a456-426614174000')
        """
        kwargs = cls._normalize_uuid_fields(kwargs)

        s = session or db.session
        stmt = db.select(cls).filter_by(**kwargs).options(*options)
        if hasattr(cls, "deleted_at"):
            stmt = stmt.where(cls.deleted_at.is_(None))  # a marked row counts as missing

        # don't automatically flush the session to avoid side effects
        with s.no_autoflush:
            return s.execute(stmt).scalar_one_or_none()

    @classmethod
    def get_by_or_404(
        cls,
        *,
        session: Session | None = None,
        options: Sequence[ExecutableOption] = (),
        **kwargs: str | int | uuid.UUID | bool | None,
    ) -> Self:
        """Get resource by field values or raise 404.

        Args:
            **kwargs: Field name and value pairs to filter by

        Returns:
            The matching model instance

        Raises:
            NotFoundError: If no matching resource is found
            TypeError: If ID field has invalid UUID format
            ForbiddenError: If user doesn't have read permission

        Example:
            >>> user = User.get_by_or_404(email='test@example.com')
        """
        # only passed when set, so a get_by override without the keyword keeps working
        params: dict[str, Any] = {**kwargs, "options": options} if options else dict(kwargs)
        resource = cls.get_by(session=session, **params)
        if not resource:
            raise NotFoundError(
                f"{cls.__name__} with {', '.join(f'{k}={v}' for k, v in kwargs.items())} doesn't exist."
            )
        return resource

    @classmethod
    def get(cls, id: uuid.UUID | str, *, session: Session | None = None) -> Self | None:
        """Get resource by ID.

        Args:
            id: Resource ID (UUID or UUID string)

        Returns:
            The matching model instance, or None if not found

        Example:
            >>> user = User.get('123e4567-e89b-12d3-a456-426614174000')
        """
        return cls.get_by(session=session, id=id)

    @classmethod
    def get_or_404(cls, id: uuid.UUID | str, *, session: Session | None = None) -> Self:
        """Get resource by ID or raise 404.

        Args:
            id: Resource ID (UUID or UUID string)

        Returns:
            The matching model instance

        Raises:
            NotFoundError: If no matching resource is found

        Example:
            >>> user = User.get_or_404('123e4567-e89b-12d3-a456-426614174000')
        """
        resource = cls.get(id, session=session)
        if not resource:
            raise NotFoundError(f"{cls.__name__} with id={id} doesn't exist.")
        return resource

    @classmethod
    def check_exists(cls, id: uuid.UUID | str, *, session: Session | None = None) -> None:
        """Check if resource exists and throw 404 otherwise.

        Args:
            id: Resource ID to check

        Raises:
            NotFoundError: If resource doesn't exist
        """
        if not cls.get(id, session=session):
            raise NotFoundError(f"{cls.__name__} with id={id} doesn't exist.")

    @classmethod
    @contextmanager
    def bypass_perms(cls, session: Session | None = None) -> Generator[None]:
        """No-op context manager for base class (overridden in perms model)."""
        yield

    def save(self, commit: bool = True, *, session: Session | None = None) -> Self:
        """Save the record: add to session and optionally commit.

        Args:
            commit: Whether to commit the transaction (default: True)

        Returns:
            The saved model instance (self)

        Raises:
            ForbiddenError: If user doesn't have permission to create/modify

        Example:
            >>> user = User(email='test@example.com')
            >>> user.save()
        """

        state = cast(InstanceState[Any], sa.inspect(self))
        is_transient = getattr(state, "transient", False)
        is_pending = getattr(state, "pending", False)
        is_new = is_transient or is_pending

        if is_new:
            self.on_before_create()
        else:
            self.on_before_update()

        s = session or db.session
        s.add(self)
        if commit:
            self.commit(is_create=is_new, session=session)

        return self

    def commit(self, is_delete: bool = False, *, is_create: bool | None = None, session: Session | None = None) -> None:
        """Commit the session and call appropriate lifecycle hooks.

        Args:
            is_delete: Whether this is a delete operation (default: False)
            is_create: Explicit flag indicating whether this commit corresponds to a creation
        """
        if is_create is None:
            state = cast(InstanceState[Any], sa.inspect(self))
            is_create = getattr(state, "pending", False) and not getattr(state, "deleted", False)

        s = session or db.session
        s.commit()
        if is_create:
            self.on_after_create()
        elif is_delete:
            self.on_after_delete()
        else:
            self.on_after_update()

    def update(
        self, commit: bool = True, *, session: Session | None = None, **kwargs: str | int | float | bool | bytes | None
    ) -> None:
        """Update model fields using key-value pairs.

        Supports updating relationships and recursively checks create permissions
        for nested objects.

        Args:
            commit: Whether to commit the transaction (default: True)
            **kwargs: Field names and values to update

        Raises:
            AttributeError: If a name is neither a mapped attribute nor a property with a setter (nothing is set)
            ForbiddenError: If user doesn't have permission to modify

        Example:
            >>> user.update(email='new@example.com', is_active=False)
        """

        # All names first: a refused one must leave the object unchanged.
        descriptors = sa.inspect(type(self)).all_orm_descriptors
        for key in kwargs:
            attr = inspect.getattr_static(type(self), key, None)
            if key in descriptors:
                descriptor = descriptors[key]
                settable = not isinstance(descriptor, hybrid_property) or descriptor.fset is not None
            else:
                settable = isinstance(attr, property) and attr.fset is not None
            if not settable:
                raise AttributeError(f"{self.__class__.__name__} has no attribute {key}")

        # NOTE: query version doesn't work with relationships:
        # stmt = sa.update(self.__class__).where(self.__class__.id == self.id).values(**kwargs)
        # db.session.execute(stmt)

        # recursively ensure that all kwargs sub-models can be created:
        self.check_create(kwargs.values())

        # Get mapper once for efficiency (instead of on each iteration)
        mapper = class_mapper(self.__class__)

        for key, val in kwargs.items():
            # use class to check for relationships:
            if key in mapper.relationships and mapper.relationships[key].uselist:
                # Clean up relationships first:
                setattr(self, key, [])
                (session or db.session).flush()
            setattr(self, key, val)
        self.save(commit=commit, session=session)

    def delete(self, commit: bool = True, *, session: Session | None = None) -> None:
        """Delete the record from the database.

        A model with ``soft_delete()`` is marked instead of removed.

        Args:
            commit: Whether to commit the transaction (default: True)

        Raises:
            ForbiddenError: If user doesn't have permission to delete

        Example:
            >>> user = User.get(user_id)
            >>> user.delete()
        """
        soft_delete = getattr(self, "soft_delete", None)
        if soft_delete is not None:
            soft_delete()
            self.save(commit=commit, session=session)
            return

        s = session or db.session
        # Refresh state if this instance is bound to the session; ignore otherwise.
        if self in s:
            s.refresh(self)

        self.on_before_delete()
        s.delete(self)
        if commit:
            self.commit(is_delete=True, is_create=False, session=session)

    def get_clone(self) -> Self:
        """Return a copy of the object with a new ID.

        Creates a detached copy of this instance with ID set to None,
        suitable for creating a duplicate record.

        Returns:
            A new instance with the same field values but no ID

        Example:
            >>> original = User.get(user_id)
            >>> clone = original.get_clone()
            >>> clone.save()  # Creates new record
        """

        # remove the object from the session (set its state to detached)
        db.session.expunge(self)

        make_transient(self)
        self.id = None  # pyright: ignore[reportAttributeAccessIssue]

        return self

    def on_before_create(self) -> None:
        """Hook to be called before creating the object.

        Override this method to add custom logic before object creation.
        """
        pass

    def on_after_create(self) -> None:
        """Hook to be called after creating the object.

        Override this method to add custom logic after object creation.
        """
        pass

    def on_before_update(self) -> None:
        """Hook to be called before updating the object.

        Override this method to add custom logic before object updates.
        """
        pass

    def on_after_update(self) -> None:
        """Hook to be called after updating the object.

        Override this method to add custom logic after object updates.
        """
        pass

    def on_before_delete(self) -> None:
        """Hook to be called before deleting the object.

        Override this method to add custom logic before object deletion.
        """
        pass

    def on_after_delete(self) -> None:
        """Hook to be called after deleting the object.

        Override this method to add custom logic after object deletion.
        """
        pass

    def check_create(self, val: list[Any] | set[Any] | tuple[Any, ...] | object) -> None:
        """Recursively validate nested models before creating them.

        Ensures nested BaseModel instances have an opportunity to perform
        their own permission checks (for example, BasePermsModel subclasses).
        """
        if isinstance(val, BaseModel):
            if val is self:
                return
            val.check_create(val)
            return

        if isinstance(val, dict):
            iterable: Iterable[object] = val.values()
        elif isinstance(val, Iterable) and not isinstance(val, (str, bytes)):
            iterable = val
        else:
            return

        for item in iterable:
            self.check_create(item)

    def __repr__(self) -> str:
        """Return string representation of the model.

        Returns:
            String in format "<ModelName id=...>"
        """
        return "<" + self.__class__.__name__ + " id=" + str(self.id) + ">"
