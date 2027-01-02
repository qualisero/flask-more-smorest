"""Extended Flask-Smorest API with authentication and permission support.

This module provides an Api class that extends Flask-Smorest's Api with
JWT authentication, permission checking, custom schema name resolution,
and health check endpoint.
"""

import datetime as dt
import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import jwt
import marshmallow as ma
import sqlalchemy as sa
from apispec import BasePlugin
from apispec.ext.marshmallow import MarshmallowPlugin
from apispec.ext.marshmallow import resolver as default_resolver
from flask import jsonify, request
from flask_jwt_extended import exceptions as jwt_exceptions
from flask_jwt_extended import verify_jwt_in_request
from flask_smorest import Api as ApiOrig
from flask_smorest.pagination import PaginationMetadataSchema
from flask_smorest.utils import prepare_response
from marshmallow import Schema
from werkzeug.exceptions import HTTPException

from ..error.error_handlers import RequestHandlers, http_problem
from ..error.exceptions import (
    BadRequestError,
    ForbiddenError,
    UnauthorizedError,
    UnprocessableEntity,
    get_error_type_uri,
)
from .jwt import init_jwt

if TYPE_CHECKING:
    from flask import Flask, Response

logger = logging.getLogger(__name__)


class _ResponseOnly(ma.Schema):
    """Base of document-only response schemas: EXCLUDE leaves `additionalProperties` out."""

    class Meta:
        unknown = ma.EXCLUDE


# RFC 7807 error body, for the OpenAPI document only. from_dict: a member named `fields` would shadow Schema.fields.
ProblemSchema = _ResponseOnly.from_dict(
    {
        "type": ma.fields.String(required=True),
        "title": ma.fields.String(required=True),
        "status": ma.fields.Integer(required=True),
        "detail": ma.fields.String(required=True),
        "instance": ma.fields.String(required=True),
        "fields": ma.fields.Dict(),
        "errors": ma.fields.Dict(),
    },
    name="ProblemSchema",
)


def _view_access(fn: Any, method: str) -> tuple[bool, bool, tuple[str, ...]]:
    """Return (public, admin, roles) of a view function for one lower-case HTTP method."""
    public_endpoint = getattr(fn, "_is_public", False)
    admin_endpoint = getattr(fn, "_is_admin", False)
    roles: tuple[str, ...] = getattr(fn, "_roles", ())
    if hasattr(fn, "view_class"):
        view_class = getattr(fn, "view_class", None)
        public_endpoint |= getattr(view_class, "_is_public", False)
        admin_endpoint |= getattr(view_class, "_is_admin", False)
        roles = roles or getattr(view_class, "_roles", ())
        # Handle MethodView classes:
        if actual_method := getattr(view_class, method, None):
            public_endpoint |= getattr(actual_method, "_is_public", False)
            admin_endpoint |= getattr(actual_method, "_is_admin", False)
            roles = getattr(actual_method, "_roles", roles)
    return public_endpoint, admin_endpoint, roles


class _FmsDoc(BasePlugin):
    """Adjust each operation: error responses, security and the pagination header."""

    def __init__(self, app: "Flask") -> None:
        super().__init__()
        self.app = app

    def operation_helper(
        self, path: str | None = None, operations: dict[str, Any] | None = None, **kwargs: Any
    ) -> None:
        rule = kwargs.get("rule")
        for method, operation in (operations or {}).items():
            # 422 and `default` are the only error codes listed.
            success = {code: resp for code, resp in operation.get("responses", {}).items() if str(code) < "400"}
            operation["responses"] = {**success, "422": HTTPStatus(422).name, "default": "DEFAULT_ERROR"}
            if rule is not None:
                public, admin, roles = _view_access(self.app.view_functions[rule.endpoint], method)
                if not self.app.config.get("DISABLE_AUTH") and (admin or roles or not public):
                    operation["security"] = [{"bearerAuth": []}]
            if operation.get("operationId", "").startswith("list"):
                for code, resp in success.items():
                    if str(code) == "200":
                        resp.setdefault("headers", {})["X-Pagination"] = "X-Pagination"


def _clean_query_param(converter: Any, field: Any, *, ret: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    # A query string cannot send null, and `writeOnly` (filters are load_only) means nothing there.
    if ret.get("in") == "query":
        schema = ret.get("schema", {})
        for node in (schema, schema.get("items", {})):
            node.pop("writeOnly", None)
            node.pop("nullable", None)
            if isinstance(types := node.get("type"), list):
                kept = [t for t in types if t != "null"]
                node["type"] = kept[0] if len(kept) == 1 else kept
            if "enum" in node:
                node["enum"] = [v for v in node["enum"] if v is not None]
            if node.get("default", ...) is None:
                del node["default"]
    return {}


def _decimal_type(converter: Any, field: Any, *, ret: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    side = field.metadata.get("decimal_side")
    if side == "read":
        types = ret.get("type")
        ret["type"] = ["string", "null"] if isinstance(types, list) else "string"
    elif side == "write":
        types = ret.pop("type", None)
        nullable = {"nullable": True} if ret.pop("nullable", False) else {}  # OpenAPI 3.0
        ret["anyOf"] = [{"type": "number", **nullable}, {"type": "string", **nullable}]
        if isinstance(types, list):
            ret["anyOf"].append({"type": "null"})
    return {}


def _drop_null_default(converter: Any, field: Any, *, ret: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    # `default: null` on a non-nullable filter makes the document invalid.
    if "default" in ret and ret["default"] is None:
        del ret["default"]
    return {}


class Api(ApiOrig):
    """Extended Api with JWT authentication and permission checking.

    This class extends Flask-Smorest's Api to automatically:
    - Configure JWT authentication in OpenAPI spec
    - Enforce authentication on non-public endpoints
    - Check admin permissions on admin-only endpoints
    - Customize schema naming for OpenAPI

    Example:
        >>> from flask import Flask
        >>> from flask_more_smorest.perms import Api
        >>>
        >>> app = Flask(__name__)
        >>> api = Api(app)
    """

    def __init__(self, app: "Flask | None" = None, *, spec_kwargs: dict[str, Any] | None = None) -> None:
        """Initialize the API with custom Marshmallow plugin.

        Args:
            app: Optional Flask application
            spec_kwargs: Optional keyword arguments for APISpec
        """
        if spec_kwargs is None:
            spec_kwargs = {}
        ma_plugin = MarshmallowPlugin(schema_name_resolver=custom_schema_name_resolver)
        spec_kwargs["marshmallow_plugin"] = ma_plugin

        super().__init__(app, spec_kwargs=spec_kwargs)

    ERROR_SCHEMA = ProblemSchema

    def register_blueprint(self, blp: Any, *, parameters: Any = None, **options: Any) -> None:
        assert self._app is not None
        with self._app.app_context():  # the document reads the config, such as `ROLES`
            super().register_blueprint(blp, parameters=parameters, **options)

    def _init_spec(self, **kwargs: Any) -> None:
        """Add the FMS plugin, security scheme and pagination header to the OpenAPI spec."""
        kwargs.setdefault("openapi_version", "3.1.0")
        assert self._app is not None  # init_app sets it before calling this
        kwargs["extra_plugins"] = [_FmsDoc(self._app), *kwargs.get("extra_plugins", ())]
        super()._init_spec(**kwargs)
        assert self.spec is not None
        assert self.ma_plugin.converter is not None
        self.spec.components.security_scheme("bearerAuth", {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"})
        self.spec.components.header(
            "X-Pagination",
            {
                "description": "Pagination metadata",
                "content": {"application/json": {"schema": PaginationMetadataSchema}},
            },
        )
        # flask-smorest's own response-only schema: correct it in the document.
        self.spec.components.schemas["PaginationMetadata"].pop("additionalProperties", None)
        self.ma_plugin.converter.add_attribute_function(_drop_null_default)
        self.ma_plugin.converter.add_attribute_function(_decimal_type)
        self.ma_plugin.converter.add_parameter_attribute_function(_clean_query_param)

    def _register_responses(self) -> None:
        """Register the default responses as problem+json."""
        assert self.spec is not None
        for status in [*HTTPStatus, None]:
            name = status.name if status else self.DEFAULT_ERROR_RESPONSE_NAME
            response: dict[str, Any] = {"description": status.phrase if status else "Default error response"}
            if status is None or not (100 <= status < 200 or status in (204, 304)):
                response["schema"] = self.ERROR_SCHEMA
            prepare_response(response, self.spec, "application/problem+json")
            self.spec.components.response(name, response, lazy=True)

    def handle_http_exception(self, error: HTTPException) -> tuple[Any, int | None, Any]:
        """Send every HTTP error, schema validation errors (webargs) included, as problem+json."""
        data: dict[str, Any] = getattr(error, "data", None) or {}
        if "messages" not in data:
            return http_problem(error)
        status = error.code or 422
        cls = BadRequestError if status == 400 else UnprocessableEntity
        body: dict[str, Any] = {
            "type": get_error_type_uri(cls.error_code()),
            "title": cls.TITLE,
            "status": status,
            "detail": "Invalid input data." if status == 422 else error.description,
            "instance": request.path,
            "errors": data["messages"],
        }
        return body, status, {**(data.get("headers") or {}), "Content-Type": "application/problem+json"}

    def init_app(self, app: "Flask", *pargs: Any, **kwargs: Any) -> None:
        """Initialize the API with a Flask application.

        Sets up OpenAPI security schemes and before_request handler
        for authentication and authorization.

        Args:
            app: Flask application to initialize
            *pargs: Additional positional arguments
            **kwargs: Additional keyword arguments
        """

        init_jwt(app)

        super().init_app(app, *pargs, **kwargs)

        # Register FMS error handlers (ApiException → 4xx, DatabaseError, etc.)
        extensions_state = app.extensions.setdefault("flask-more-smorest", {})
        if not extensions_state.get("error_handlers_registered", False):
            RequestHandlers(app)
            extensions_state["error_handlers_registered"] = True

        # Register health check endpoint
        self._register_health_endpoint(app)

        extensions_state = app.extensions.setdefault("flask-more-smorest", {})
        if not extensions_state.get("require_login_registered", False):

            @app.before_request
            def require_login() -> None:
                if not request.endpoint or request.endpoint.startswith("api-docs"):
                    return
                admin_endpoint = False
                roles: tuple[str, ...] = ()
                if request.endpoint in app.view_functions:
                    public_endpoint, admin_endpoint, roles = _view_access(
                        app.view_functions[request.endpoint], request.method.lower()
                    )
                    if public_endpoint and not admin_endpoint and not roles:
                        return
                try:
                    # NOTE: we do not completely skip auth if DISABLE_AUTH=1, in case the endpoint relies on authenticated user context
                    verify_jwt_in_request()
                except (jwt_exceptions.JWTExtendedException, jwt.PyJWTError):
                    if app.config.get("DISABLE_AUTH", False):
                        return
                    raise UnauthorizedError("Missing or invalid token.")

                if admin_endpoint:
                    from .user_context import is_current_user_admin

                    if not is_current_user_admin():
                        raise ForbiddenError("Admin access only.")

                if roles:
                    from .user_context import get_current_user, is_current_user_admin

                    user = get_current_user()
                    if not is_current_user_admin() and not (user and any(user.has_role(r) for r in roles)):
                        raise ForbiddenError(f"One of these roles is required: {', '.join(roles)}.")

            extensions_state["require_login_registered"] = True

    def _register_health_endpoint(self, app: "Flask") -> None:
        """Register /health endpoint for monitoring and load balancers.

        The health endpoint provides:
        - Application status (healthy/unhealthy)
        - Database connectivity check
        - Timestamp

        This endpoint is public and does not require authentication.

        Args:
            app: Flask application to register the endpoint on
        """
        # Allow customizing the health endpoint path
        health_path = app.config.get("HEALTH_ENDPOINT_PATH", "/health")

        # Skip if disabled
        if not app.config.get("HEALTH_ENDPOINT_ENABLED", True):
            logger.debug("Health endpoint disabled via HEALTH_ENDPOINT_ENABLED=False")
            return

        @app.route(health_path)
        def health_check() -> tuple["Response", int]:
            """Health check endpoint for load balancers and monitoring.

            Returns:
                JSON response with health status and 200/503 status code
            """
            from ..sqla import db

            health: dict[str, Any] = {
                "status": "healthy",
                "timestamp": dt.datetime.now(dt.UTC).isoformat(),
            }

            # Check database connectivity
            try:
                db.session.execute(sa.text("SELECT 1"))
                health["database"] = "connected"
            except Exception as e:
                logger.error("Health check failed: database error - %s", str(e))
                health["database"] = "disconnected"
                health["status"] = "unhealthy"
                return jsonify(health), 503

            return jsonify(health), 200

        # Mark as public endpoint
        health_check._is_public = True  # pyright: ignore[reportFunctionMemberAccess]

        logger.debug("Registered health endpoint at %s", health_path)


def custom_schema_name_resolver(schema: type[Schema], **kwargs: str | bool) -> str:
    """Schema name resolver for the OpenAPI spec.

    Schemas whose shape is modified per instance (``partial=``, ``only=``, or an
    ``exclude=`` beyond what ``Meta.exclude`` already declares) are inlined so that
    one class never produces several conflicting components. Class-level
    ``Meta.exclude`` has exactly one shape and keeps its component name.
    """
    if getattr(schema, "partial", None) or getattr(schema, "only", None):
        return ""
    # Instance-level exclude only: Meta.exclude is merged into schema.exclude by marshmallow.
    inst_exclude: set[str] = set(getattr(schema, "exclude", ()))
    meta_exclude: set[str] = set(getattr(getattr(schema, "opts", None), "exclude", ()))
    if inst_exclude - meta_exclude:
        return ""
    if schema.__class__.__name__ == "NestedSchema":
        return ""
    return default_resolver(schema)
