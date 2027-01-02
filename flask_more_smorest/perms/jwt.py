import logging
import uuid
from typing import Any

from flask import Flask, Response
from flask_jwt_extended import JWTManager

from ..error.exceptions import UnauthorizedError
from .models.abstract_user import AbstractUser

logger = logging.getLogger(__name__)


def init_jwt(app: Flask) -> None:
    """Initialize JWTManager with user lookup callbacks.

    Args:
        app: Flask application to initialize JWT for

    Raises:
        RuntimeError: If JWT_SECRET_KEY is not set in production
            (when DEBUG and TESTING are both False)
    """
    jwt_secret = app.config.get("JWT_SECRET_KEY")
    is_production = not app.debug and not app.testing

    if not jwt_secret:
        if is_production:
            raise RuntimeError(
                "JWT_SECRET_KEY is required in production. "
                "Set app.config['JWT_SECRET_KEY'] or the JWT_SECRET_KEY environment variable. "
                "Generate a secure key with: python -c 'import secrets; print(secrets.token_hex(32))'"
            )
        logger.warning(
            "JWT_SECRET_KEY is not set. This is insecure and will raise an error in production. "
            "Set app.config['JWT_SECRET_KEY'] before deploying."
        )

    jwt = JWTManager()
    jwt.init_app(app)
    # flask-jwt-extended registers its error handlers on init_app only for the app it
    # was constructed with; there is no public API to attach them to another app.
    jwt._set_error_handler_callbacks(app)  # pyright: ignore[reportPrivateUsage]

    # Routes with @jwt_required() answer like the library, not with {"msg": ...}.
    def _unauthorized(*_: object) -> Response:
        return UnauthorizedError("Missing or invalid token.").make_error_response()

    for register in (
        jwt.unauthorized_loader,
        jwt.invalid_token_loader,
        jwt.expired_token_loader,
        jwt.user_lookup_error_loader,
        jwt.token_verification_failed_loader,
        jwt.needs_fresh_token_loader,
        jwt.revoked_token_loader,
    ):
        register(_unauthorized)

    # PyJWT only checks "exp" when present: refuse tokens that never expire.
    @jwt.token_verification_loader
    def _has_exp(_header: dict[str, Any], payload: dict[str, Any]) -> bool:
        return "exp" in payload

    # Set up user_identity_lookup for JWT
    @jwt.user_identity_loader
    def user_identity_lookup(user: AbstractUser | uuid.UUID) -> str:
        return str(user)

    # Set up user_lookup_callback for JWT
    @jwt.user_lookup_loader
    def user_lookup_callback(_jwt_header: dict[str, Any], jwt_data: dict[str, Any]) -> AbstractUser | None:
        from ..sqla import db
        from .user_registry import get_user_model

        User = get_user_model()

        identity = jwt_data["sub"]
        user = db.session.get(User, uuid.UUID(identity))

        # Login refuses disabled users too, but a token may be older than the change.
        if user is None or not user.is_enabled:
            return None

        return user
