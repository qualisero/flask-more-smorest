"""Base permission-aware model for Flask-More-Smorest."""

import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any, Self, cast

import sqlalchemy as sa
from flask import has_request_context
from flask_jwt_extended import exceptions
from sqlalchemy.orm import Session
from sqlalchemy.orm.state import InstanceState
from werkzeug.exceptions import Unauthorized

from flask_more_smorest.perms.user_context import ROLE_ADMIN, ROLE_SUPERADMIN

from ..error.exceptions import ForbiddenError, UnauthorizedError
from ..sqla import BaseModel as SQLABaseModel

logger = logging.getLogger(__name__)

# Per thread and task, so a bypass never covers another request.
_bypassed: ContextVar[frozenset[type]] = ContextVar("flask_more_smorest_bypassed", default=frozenset())


def rollback_session_on_refusal[**P, R](method: Callable[P, R]) -> Callable[P, R]:
    """Roll back the caller's ``session=`` when a permission check refuses (ForbiddenError covers db.session)."""

    @wraps(method)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return method(*args, **kwargs)
        except (ForbiddenError, UnauthorizedError):
            session = kwargs.get("session")
            if isinstance(session, Session):
                session.rollback()
            raise

    return wrapper


class BasePermsModel(SQLABaseModel):
    """Base model with permission checking.

    Attributes:
        perms_disabled: Disable permission checks (default: False)

    Example:
        >>> class Article(BasePermsModel):
        ...     title: Mapped[str] = mapped_column(sa.String(200))
        ...     def _can_write(self, user) -> bool:
        ...         return user is not None and self.user_id == user.id
    """

    __abstract__ = True
    perms_disabled = False

    def __init__(self, **kwargs: object) -> None:
        """Initialize model after checking sub-fields can be created."""
        from .user_registry import ensure_models_initialized

        ensure_models_initialized()
        self.check_create(kwargs.values())
        super().__init__(**kwargs)

    @classmethod
    @contextmanager
    def bypass_perms(cls, session: Session | None = None) -> Generator[None]:
        """Temporarily disable permission checking for this model class.

        `session` is accepted and unused: the bypass is not tied to a session.

        Example:
            >>> with Article.bypass_perms():
            ...     article.delete()  # No permission check
        """
        token = _bypassed.set(_bypassed.get() | {cls})
        try:
            yield
        finally:
            _bypassed.reset(token)

    @classmethod
    def _perms_bypassed(cls) -> bool:
        """True if the class is switched off or a bypass_perms block of it or a parent is open here."""
        return cls.perms_disabled or any(issubclass(cls, c) for c in _bypassed.get())

    @property
    def is_writable(self) -> bool:
        """What can_write() answers for the current user; True outside a request.

        ``_can_read``, ``_can_write`` and ``_can_create`` rules must return False and never raise:
        a ``ForbiddenError`` raised by a rule rolls the session back once per listed row.
        """
        if not has_request_context():
            return True
        try:
            return self.can_write()
        except Exception:  # a flag in a dump must not fail the response
            return False

    def _should_bypass_perms(self) -> bool:
        # self.perms_disabled: a single record can be switched off too.
        return self.perms_disabled or self._perms_bypassed() or not has_request_context()

    @classmethod
    def _user_bypasses_perms(cls, user: Any) -> bool:
        """User-side half of _check_admin_bypass: no target instance needed.

        True when perms are disabled, outside a request context, or the user is admin.
        """
        if cls._perms_bypassed() or not has_request_context():
            return True
        return user is not None and (user.has_role(ROLE_ADMIN) or user.has_role(ROLE_SUPERADMIN))

    def _check_admin_bypass(self, user: Any) -> bool:
        """Check if current operation should bypass due to admin privileges.

        Returns True if:
        - Permissions are disabled (bypass_perms context)
        - Not in request context
        - Current user is admin AND target is not admin-protected

        Returns:
            True if permission check should be skipped
        """
        if self._should_bypass_perms():
            return True

        # Don't auto-allow if target has is_admin=True
        if getattr(self, "is_admin", False):
            return False

        return self._user_bypasses_perms(user)

    def _execute_permission_check(self, check_func: Callable[[], bool], operation: str) -> bool:
        """Execute permission check with consistent error handling.

        Args:
            check_func: Permission check function
            operation: Operation name for logging

        Returns:
            True if permission check passes

        Raises:
            UnauthorizedError: If user authentication is required
        """
        try:
            return check_func()
        except (exceptions.JWTExtendedException, Unauthorized):
            raise UnauthorizedError("User must be authenticated.")
        except RuntimeError as e:
            if not has_request_context():
                raise UnauthorizedError("User must be authenticated.")
            raise e

    def can_write(self, user: Any = None) -> bool:
        """Check if current user has write permission."""

        if user is None:
            from .user_context import get_current_user

            user = get_current_user()

        if self._check_admin_bypass(user):
            return True

        if getattr(sa.inspect(self), "transient", False):
            return self._execute_permission_check(lambda: self._can_create(user), "create")

        return self._execute_permission_check(lambda: self._can_write(user), "write")

    def can_read(self, user: Any = None) -> bool:
        """Check if current user has read permission."""

        if user is None:
            from .user_context import get_current_user

            user = get_current_user()

        if self._check_admin_bypass(user):
            return True

        # A not-yet-persisted object is readable by its creator.
        if getattr(self, "id", None) is None:
            return True

        return self._execute_permission_check(lambda: self._can_read(user), "read")

    def can_create(self, user: Any = None) -> bool:
        """Check if current user can create objects."""

        if user is None:
            from .user_context import get_current_user

            user = get_current_user()

        if self._check_admin_bypass(user):
            return True

        return self._execute_permission_check(lambda: self._can_create(user), "create")

    def _can_write(self, user: Any) -> bool:
        """Internal permission check for write/update/delete operations.

        This method MUST be overridden by subclasses to define write permissions.
        It is called by the public `can_write()` and `delete()` methods.

        Args:
            user: The currently authenticated user object (or None)

        Returns:
            bool: True if operation is allowed, False otherwise.
                  Defaults to False (deny all) for safety.
        """
        return False

    def _can_create(self, user: Any) -> bool:
        """Internal permission check for creation operations.

        This method SHOULD be overridden by subclasses if create logic differs
        from default (allow all). It is called by `can_create()` and `save()`.

        Args:
            user: The currently authenticated user object (or None)

        Returns:
            bool: True if creation is allowed, False otherwise.
                  Defaults to True (allow all).
        """
        return True

    def _can_read(self, user: Any) -> bool:
        """Internal permission check for read operations.

        This method SHOULD be overridden by subclasses.
        It is called by `can_read()` and `get_by()`.

        Args:
            user: The currently authenticated user object (or None)

        Returns:
            bool: True if read is allowed, False otherwise.
                  Defaults to calling `_can_write()` (if you can write, you can read).
        """
        return self._can_write(user)

    @classmethod
    def _readable_filter(cls, user: Any) -> sa.ColumnElement[bool] | None:
        """SQL criterion selecting the rows `user` may read, used by CRUD INDEX routes.

        Return None (default) when the rule cannot be expressed in SQL; the index then
        falls back to calling can_read() on every row, which is correct but loads the
        whole result set. Return sa.true() for models readable by everyone who can
        reach the endpoint.
        """
        return None

    def _check_permission(self, operation: str) -> None:
        """Ensure permissions exist before mutating resource.

        Logs permission denials at WARNING level for debugging.

        Args:
            operation: Operation type ('write', 'create', 'delete')

        Raises:
            ForbiddenError: If user doesn't have permission
        """
        from .user_context import get_current_user_id

        permission_methods = {
            "write": (self.can_write, "modify"),
            "create": (self.can_create, "create"),
            "delete": (self.can_write, "delete"),
        }
        check_method, action = permission_methods[operation]
        if not check_method():
            user_id = get_current_user_id()

            # Determine the reason for permission failure
            reason = self._get_permission_failure_reason(operation)

            logger.warning(
                "Permission denied: user %s cannot %s %s (id=%s): %s",
                user_id,
                action,
                self.__class__.__name__,
                self.id,
                reason or "permission denied",
            )

            raise ForbiddenError(
                operation=action,
                resource_type=self.__class__.__name__,
                resource_id=None if action == "create" else self.id,
            )

    def _get_permission_failure_reason(self, operation: str) -> str | None:
        """Determine the reason for permission failure.

        Override in subclasses to provide specific failure reasons.

        Args:
            operation: Operation type ('write', 'create', 'delete')

        Returns:
            Human-readable reason string, or None for generic denial

        Example:
            >>> def _get_permission_failure_reason(self, operation: str) -> str | None:
            ...     from .user_context import get_current_user
            ...     user = get_current_user()
            ...     if user is None:
            ...         return "not authenticated"
            ...     if operation == "write" and self.published:
            ...         return "cannot modify published articles"
            ...     return None
        """
        from .user_context import get_current_user

        user = get_current_user()
        if user is None:
            return "not authenticated"
        return None  # Generic "permission denied"

    @rollback_session_on_refusal
    def save(self, commit: bool = True, *, session: Session | None = None) -> Self:
        """Extend BaseModel save with permission checks."""
        state = cast(InstanceState[Any], sa.inspect(self))
        if getattr(state, "transient", False) or getattr(state, "pending", False):
            self._check_permission("create")
        else:
            self._check_permission("write")
        return super().save(commit=commit, session=session)

    @rollback_session_on_refusal
    def update(self, commit: bool = True, *, session: Session | None = None, **kwargs: Any) -> None:
        """Refuse before touching anything: save() only sees the record with the new values."""
        state = cast(InstanceState[Any], sa.inspect(self))
        if not (getattr(state, "transient", False) or getattr(state, "pending", False)):
            self._check_permission("write")
        super().update(commit=commit, session=session, **kwargs)

    @rollback_session_on_refusal
    def delete(self, commit: bool = True, *, session: Session | None = None) -> None:
        """Extend BaseModel delete with permission checks."""
        self._check_permission("delete")
        return super().delete(commit=commit, session=session)

    @classmethod
    def get_by(cls, *, session: Session | None = None, **kwargs: Any) -> Self | None:
        """Get resource by field values with permission check.

        Returns:
            Instance if found and can_read() is True
            None if not found
            None if found but can_read() is False and RETURN_404_ON_ACCESS_DENIED is True
        Raises:
            ForbiddenError: If found but can_read() is False
        """
        from flask import current_app

        res = super().get_by(session=session, **kwargs)
        if res is None:
            return None

        if res.can_read():
            return res

        if current_app and current_app.config.get("RETURN_404_ON_ACCESS_DENIED"):
            return None

        # After a lookup by other columns the caller never sent the id and must not learn it.
        resource_id = res.id if "id" in kwargs else None
        raise ForbiddenError(operation="read", resource_type=cls.__name__, resource_id=resource_id)

    def check_create(
        self, val: list[Any] | set[Any] | tuple[Any, ...] | object, _visited: set[int] | None = None
    ) -> None:
        """Recursively check that all BaseModel instances can be created.

        Args:
            val: Value or collection of values to check
            _visited: Internal set of visited object IDs to prevent infinite recursion

        Raises:
            ForbiddenError: If any nested object cannot be created
        """
        if _visited is None:
            _visited = set()

        obj_id = id(val)
        if obj_id in _visited:
            return
        _visited.add(obj_id)

        if isinstance(val, BasePermsModel):
            if getattr(sa.inspect(val), "transient", False) and not val.can_create():
                raise ForbiddenError(operation="create", resource_type=type(val).__name__)
        elif isinstance(val, list | set | tuple):
            for x in val:
                self.check_create(x, _visited=_visited)
