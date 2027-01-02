"""User schemas."""

from typing import TYPE_CHECKING, Any

from flask import current_app
from marshmallow import EXCLUDE, Schema, ValidationError, fields, pre_load, validate

from ..sqla.base_model import BaseSchema
from ..sqla.schema import SafeStr
from ..utils import validate_password_length
from .models.base_roles import BaseRoleEnum
from .user_registry import get_user_model

if TYPE_CHECKING:

    class BaseUserSchema(BaseSchema):
        pass

    StrList = fields.List[str]
else:
    BaseUserSchema = get_user_model().Schema
    StrList = fields.List  # not subscriptable on marshmallow 3


class KnownRole(validate.Validator):
    """Refuse a role name that is not in the `ROLES` of the application."""

    @property
    def choices(self) -> tuple[str, ...]:
        """The names in config `ROLES`, by default those of `BaseRoleEnum`; the document lists them."""
        # No app: a plain `flask_smorest.Api` builds the document outside an app context.
        config = current_app.config if current_app else {}
        return tuple(str(name).upper() for name in config.get("ROLES", BaseRoleEnum.__members__))

    def __call__(self, value: str) -> str:
        if value.upper() not in self.choices:
            raise ValidationError(f"Must be one of: {', '.join(self.choices)}.")
        return value


class RoleNames(StrList):
    """Roles as names: dumped from the user's `role_names`, loaded as a list of known names."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(SafeStr(validate=KnownRole()), **kwargs)

    def get_value(self, obj: Any, attr: str, *args: Any, **kwargs: Any) -> Any:
        return super().get_value(obj, "role_names", *args, **kwargs)


_EMAIL_CHECKS = (
    validate.Regexp(r"^[^@\s]+@[^@\s]+$", error="Not a valid email address."),
    validate.ContainsNoneOf("\n"),  # `$` also matches before a final newline
)


class UserSchema(BaseUserSchema):
    """Public user schema - extends auto-generated schema."""

    check_email_pattern = True

    password = fields.Str(required=True, load_only=True, validate=[validate.Length(min=1), validate_password_length])
    old_password = fields.Str(
        load_only=True, load_default=None, metadata={"update_only": True}, validate=validate_password_length
    )
    roles = RoleNames(metadata={"default": []})
    is_enabled = fields.Boolean(metadata={"default": True})
    is_admin = fields.Bool(dump_only=True)
    is_superadmin = fields.Bool(dump_only=True)

    def on_bind_field(self, field_name: str, field_obj: "fields.Field[Any]") -> None:
        super().on_bind_field(field_name, field_obj)
        if field_name == "email" and self.check_email_pattern:
            field_obj.validators = [*field_obj.validators, *_EMAIL_CHECKS]


class UserLoginSchema(UserSchema):
    """Schema for user login."""

    check_email_pattern = False  # a stored address must still be able to log in
    domain = fields.Str(required=False, load_default=None)

    class Meta:
        fields = ("email", "password", "domain")

    @pre_load
    def normalize_email(self, data: dict[str, Any], **kwargs: object) -> dict[str, Any]:
        """Normalize email to lowercase for case-insensitive login."""
        if data.get("email"):
            data["email"] = data["email"].lower()
        return data


class TokenSchema(Schema):
    """Schema for JWT token response."""

    class Meta:
        unknown = EXCLUDE  # response only: no `additionalProperties` in the document

    access_token = fields.Str(required=True)
    token_type = fields.Str(dump_default="bearer")
