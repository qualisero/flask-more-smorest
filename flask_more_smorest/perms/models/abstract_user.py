"""Abstract User model for Flask-More-Smorest authentication system.

Provides abstract base for User models with email/password auth, roles, settings, and tokens.
This is an abstract model - no table is created. Inherit from this to create concrete User models.
"""

from __future__ import annotations

import enum
import logging
import uuid
from typing import TYPE_CHECKING, Any, ClassVar, Self, TypeVar

import sqlalchemy as sa
from sqlalchemy.ext.declarative import declared_attr
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from ...error.exceptions import ForbiddenError, UnprocessableEntity
from ...utils import check_password, hash_password
from ..base_perms_model import BasePermsModel, rollback_session_on_refusal
from ..user_context import AdminRole

if TYPE_CHECKING:
    from .abstract_role import AbstractUserRole
    from .abstract_setting import AbstractUserSetting
    from .abstract_token import AbstractToken

logger = logging.getLogger(__name__)


UserT = TypeVar("UserT", bound="AbstractUser")


class AbstractUser(BasePermsModel):
    """Abstract User model with email/password auth, roles, and domain support.

    This is an abstract base class - it does NOT create a database table.
    Subclasses must define concrete fields and table configuration.

    **Features (all inherited):**
    - Email/password authentication
    - Roles management via UserRole relationship
    - Settings management via UserSetting relationship
    - Token management via Token relationship
    - Permission checks (_can_read, _can_write, _can_create)
    - Admin properties (is_admin, is_superadmin)
    - Role checking (has_role, list_roles)

    **Subclassing example:**

    .. code-block:: python

        from flask_more_smorest.perms import AbstractUser, init_fms

        class CustomUser(AbstractUser):
            # Optional: custom fields only
            bio: Mapped[str | None] = mapped_column(sa.String(500))

            def _can_write(self, user) -> bool:
                return super()._can_write(user)

        # Register with the system
        init_fms(user=CustomUser)
    """

    __abstract__ = True  # No table is created
    __tablename__ = "users"
    __table_args__ = {"extend_existing": True}  # noqa: RUF012
    __schema_exclude__: ClassVar[tuple[str, ...]] = ("password_hash",)

    email: Mapped[str] = mapped_column(sa.String(255), unique=True, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)
    is_enabled: Mapped[bool] = mapped_column(
        sa.Boolean(),
        default=True,
        nullable=False,
        server_default=sa.true(),
    )

    @declared_attr
    def roles(cls) -> Mapped[list[AbstractUserRole]]:
        from ..user_registry import get_role_model

        return relationship(
            lambda: get_role_model(),
            back_populates="user",
            cascade="all, delete-orphan",
            enable_typechecks=False,
        )

    @declared_attr
    def settings(cls) -> Mapped[list[AbstractUserSetting]]:
        from ..user_registry import get_setting_model

        return relationship(
            lambda: get_setting_model(),
            back_populates="user",
            cascade="all, delete-orphan",
        )

    @declared_attr
    def tokens(cls) -> Mapped[list[AbstractToken]]:
        from ..user_registry import get_token_model

        return relationship(
            lambda: get_token_model(),
            back_populates="user",
            cascade="all, delete-orphan",
        )

    def __init__(self, **kwargs: object):
        """Create new user with optional password hashing."""
        password = kwargs.pop("password", None)
        names = self._pop_role_names(kwargs)
        super().__init__(**kwargs)
        if names is not None:
            self.set_roles(names)
        if password:
            if not isinstance(password, str):
                raise TypeError("Password must be a string")
            self.set_password(password)

    @staticmethod
    def _pop_role_names(kwargs: dict[str, Any]) -> list[str] | None:
        """Take `roles` out of kwargs when it lists names; role objects stay for the relationship."""
        roles = kwargs.get("roles")
        if isinstance(roles, list) and all(isinstance(r, str) for r in roles):
            return kwargs.pop("roles")
        return None

    @classmethod
    def get_current_user(cls: type[UserT]) -> UserT | None:
        """Get the current authenticated user of this User subclass.

        This provides zero-boilerplate typed access to the current user.
        Uses the application's configured authentication (JWT or custom getter).

        Returns:
            Current user instance of this User subclass if authenticated, None otherwise

        Example:
            >>> user = AbstractUser.get_current_user()
            >>> user = MyCustomUser.get_current_user()
        """
        from ..user_context import get_current_user

        # The overload in get_current_user handles the type narrowing
        return get_current_user(cls)

    def normalize_email(self, email: str | None) -> str | None:
        """Normalize email to lowercase for case-insensitive lookups.

        Emails are automatically converted to lowercase when set, ensuring:
        - Case-insensitive login (user@example.com == USER@EXAMPLE.COM)
        - Prevention of duplicate registrations with different cases
        - Efficient database queries using the email index
        - Consistent email storage throughout the application

        Args:
            email: Email address to normalize

        Returns:
            Lowercase email address, or None if email is None
        """
        return email.lower() if email else email

    def set_password(self, password: str) -> None:
        """Set password with secure hashing."""
        self.password_hash = hash_password(password)

    def is_password_correct(self, password: str) -> bool:
        """Check if provided password matches stored hash."""
        return isinstance(password, str) and check_password(password, self.password_hash)

    @rollback_session_on_refusal
    def update(self, commit: bool = True, *, session: Session | None = None, **kwargs: Any) -> None:
        """Update user with password handling."""
        if "password_hash" in kwargs:
            raise AttributeError(f"{self.__class__.__name__} has no attribute password_hash")
        password = kwargs.pop("password", None)
        old_password = kwargs.pop("old_password", None)

        names = self._pop_role_names(kwargs)
        if (
            names is not None
            and not self._should_bypass_perms()
            and (me := self.get_current_user()) is not None
            and me.id == self.id
            and {n.upper() for n in names} != set(self.role_names)
        ):
            raise ForbiddenError("Only another admin can change your roles.")

        # Only your own password needs the old one; an admin resets another user's without it.
        if (
            password
            and not self._should_bypass_perms()
            and (me := self.get_current_user()) is not None
            and me.id == self.id
        ):
            if old_password is None:
                message = "Must provide old_password to set new password."
                raise UnprocessableEntity(fields={"old_password": message}, message=message)
            if not self.is_password_correct(str(old_password)):
                message = "Old password is incorrect."
                raise UnprocessableEntity(fields={"old_password": message}, message=message, location="json")

        if kwargs.get("is_enabled", self.is_enabled) != self.is_enabled and not self._should_bypass_perms():
            current_user = self.get_current_user()
            if current_user is None or current_user.id == self.id or not current_user.is_admin:
                raise ForbiddenError("Only another admin can enable or disable an account.")

        if names is not None:
            # Refuse before the roles change: super().update() would only check afterwards.
            self._check_permission("write")
            self.set_roles(names)

        super().update(commit=False, session=session, **kwargs)
        if password:
            self.set_password(str(password))
        self.save(commit=commit, session=session)

    @rollback_session_on_refusal
    def delete(self, commit: bool = True, *, session: Session | None = None) -> None:
        """Delete the user; nobody deletes their own account."""
        if not self._should_bypass_perms() and (me := self.get_current_user()) is not None and me.id == self.id:
            raise ForbiddenError("Only another admin can delete your account.")
        super().delete(commit=commit, session=session)

    @property
    def is_admin(self) -> bool:
        """Check if user has admin privileges."""
        from ..user_context import ROLE_ADMIN, ROLE_SUPERADMIN

        return self.has_role(ROLE_ADMIN) or self.has_role(ROLE_SUPERADMIN)

    @property
    def is_superadmin(self) -> bool:
        """Check if user has superadmin privileges."""
        from ..user_context import ROLE_SUPERADMIN

        return self.has_role(ROLE_SUPERADMIN)

    def has_role(self, role: AdminRole | str | enum.Enum, domain_name: str | None = None) -> bool:
        """Check if user has specified role, optionally scoped to domain.

        Args:
            role: Role to check (string or enum value)
            domain_name: Optional domain name to scope the check

        Returns:
            True if user has the role, False otherwise

        Example:
            >>> user.has_role("ADMIN")
            True
            >>> user.has_role("ADMIN", domain_name="main")
            True
        """
        # Normalize role to uppercase string for comparison
        # This handles both enum values and string inputs
        role_str = role.value.upper() if isinstance(role, enum.Enum) else str(role).upper()

        roles = self.roles
        return bool(
            any(
                r.role == role_str
                and (domain_name is None or r.domain is None or r.domain.name == domain_name or r.domain.name == "*")
                for r in roles
            )
        )

    def list_roles(self) -> list[str]:
        """List user roles as strings."""
        roles = self.roles
        return [r.role for r in roles]

    @property
    def role_names(self) -> list[str]:
        """Sorted role names, each once."""
        return sorted({r.role for r in self.roles})

    def set_roles(self, names: list[str]) -> None:
        """Make `role_names` equal `names`, adding and removing global rows only.

        Raises:
            UnprocessableEntity: If a dropped name is held in a domain (nothing changes).
            ForbiddenError: If the caller may not add or remove one of the role rows (nothing changes).
        """
        from ..user_registry import get_role_model

        role_cls = get_role_model()
        old = set(self.role_names)
        new = {n.upper() for n in names}
        dropped = old - new
        for name in sorted(dropped):
            if any(r.role == name and r.domain_id is not None for r in self.roles):
                message = f"{name} is a role in a domain and cannot be removed here."
                raise UnprocessableEntity(fields={"roles": message}, message=message)
        removed = [r for r in self.roles if r.role in dropped]
        added = [role_cls(role=n, domain_id="*") for n in sorted(new - old)]
        if not self._should_bypass_perms():
            for row in added:
                row.user_id = self.id  # so the "nobody for their own elevated role" rule sees the owner
                row._check_permission("create")
            for row in removed:
                row._check_permission("delete")
        self.roles = [r for r in self.roles if r not in removed] + added

    def _can_read(self, user: Self | None) -> bool:
        """Default read permission: users can read their own profile.

        Args:
            user: The current authenticated user, or None
        """

        if not user:
            return False
        try:
            return self.id == user.id or user.is_admin
        except Exception:
            return False

    @classmethod
    def _readable_filter(cls, user: Any) -> sa.ColumnElement[bool] | None:
        """Return SQL criterion; falls back to per-row when _can_read is overridden."""
        if cls._can_read is not AbstractUser._can_read:
            return None
        # Admin case handled by _user_bypasses_perms before this is consulted.
        if not user:
            return sa.false()
        return cls.id == user.id

    def _can_write(self, user: Self | None) -> bool:
        """Default write permission: users can edit their own profile.

        Args:
            user: The current authenticated user, or None
        """

        if not user:
            return False
        try:
            if self.id == user.id:
                return True
            if self.is_admin:
                return user.is_superadmin
            return user.is_admin
        except Exception:
            return False

    def _can_create(self, user: Self | None) -> bool:
        """Default create permission: admins can create users, or public registration if enabled.

        Args:
            user: The current authenticated user, or None
        """

        # Check if public registration is enabled on the class
        if getattr(self.__class__, "PUBLIC_REGISTRATION", False):
            return True
        return user is not None and user.is_admin

    # Concrete methods that use relationships - available to all User models
    @property
    def num_tokens(self) -> int:
        """Get number of tokens for this user."""
        return len(self.tokens)

    @property
    def domain_ids(self) -> set[uuid.UUID | str]:
        """Return set of domain IDs the user has roles for."""
        return {r.domain_id or "*" for r in self.roles}

    def has_domain_access(self, domain_id: uuid.UUID | None) -> bool:
        """Check if user has access to a specific domain.

        Users have access to a domain if they have any role associated with that domain,
        or if they have a wildcard role (*). Superadmins automatically have access.

        Args:
            domain_id: Domain UUID to check access for, or None for global access

        Returns:
            True if user has access to the domain, False otherwise

        Example:
            >>> user.has_domain_access(domain_id)
            True
            >>> user.has_domain_access(None)  # Global access check
            True
        """
        return domain_id is None or domain_id in self.domain_ids or "*" in self.domain_ids
