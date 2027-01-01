"""Testing helpers for Flask-More-Smorest.

Provides context managers and utility functions to simplify testing
authenticated endpoints and permission-based views.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from flask import has_app_context

if TYPE_CHECKING:
    from flask.testing import FlaskClient

__all__ = ["as_admin", "as_user", "clear_registration"]


def clear_registration() -> None:
    """Clear the custom user registration.

    This is a proxy to :func:`flask_more_smorest.perms.clear_registration`
    for convenience in test files.

    Useful for testing to reset to default JWT behavior after registering
    custom user classes or getters.

    Example:

    .. code-block:: python

        from flask_more_smorest.testing import clear_registration
        from flask_more_smorest.perms import init_fms

        def test_with_custom_user():
            init_fms(user=MyUser)
            # ... test ...
            clear_registration()  # Reset for next test
    """
    from .perms.user_registry import clear_registration as _clear_registration

    _clear_registration()


@contextmanager
def as_user(client: FlaskClient, user: Any, additional_claims: dict[str, Any] | None = None) -> Generator[None]:
    """Context manager to set JWT authentication for a user in test requests.

    This simplifies testing authenticated endpoints by automatically setting
    the JWT token in request headers.

    Args:
        client: Flask test client
        user: User to authenticate as, or its id (string or UUID)
        additional_claims: Optional additional JWT claims to include in the token

    Yields:
        None

    Example:

    .. code-block:: python

        from flask_more_smorest import User
        from flask_more_smorest.testing import as_user

        def test_get_my_profile(client, db_session):
            # Create test user
            user = User(email="test@example.com", password="password123")
            user.save()

            # Test authenticated endpoint
            with as_user(client, user):
                response = client.get("/api/users/me/")
                assert response.status_code == 200
                assert response.json["email"] == "test@example.com"

    Example with additional claims:

    .. code-block:: python

        with as_user(client, user.id, additional_claims={"custom_claim": "value"}):
            response = client.get("/api/users/me/")
            # Token will include custom_claim

    Note:
        This context manager sets client.environ_base with the authorization header.
        The Flask test client will include these headers in all requests made
        within the context.
    """
    from flask_jwt_extended import create_access_token

    user_id = getattr(user, "id", user)

    # Create token with user identity
    token = create_access_token(identity=str(user_id), additional_claims=additional_claims or {})

    # Set authorization header for all requests within context
    # Note: Flask test client environ_base uses HTTP_ prefix for headers
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    # Save original environ_base and set new one with auth header
    original_environ_base = client.environ_base
    client.environ_base = {**(original_environ_base or {}), **headers}

    try:
        yield
    finally:
        # Restore original environ_base
        client.environ_base = original_environ_base


@contextmanager
def as_admin(client: FlaskClient, user: Any, additional_claims: dict[str, Any] | None = None) -> Generator[None]:
    """Like :func:`as_user`, but refuse a user who is not an admin.

    Args:
        client: Flask test client
        user: Admin user to authenticate as, or its id (string or UUID)
        additional_claims: Optional additional JWT claims to include in the token

    Yields:
        None

    Raises:
        ValueError: The user does not exist or does not have the admin role.

    Example:

    .. code-block:: python

        with as_admin(client, admin):
            assert client.get("/api/users/").status_code == 200
    """
    from .perms.user_registry import get_user_model
    from .sqla import db

    # Push a context only when the test has none: its session sees flushed, uncommitted users.
    with nullcontext() if has_app_context() else client.application.app_context():
        user_model = get_user_model()
        identity = sa.inspect(user).identity if isinstance(user, user_model) else (uuid.UUID(str(user)),)
        record = db.session.get(user_model, identity[0]) if identity else None  # None: never saved
        if record is None or not record.is_admin:
            raise ValueError("as_admin needs a user with the admin role")
        context = as_user(client, record.id, additional_claims)
        context.__enter__()  # the token needs the app context, the header does not

    try:
        yield
    finally:
        context.__exit__(None, None, None)
