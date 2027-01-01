"""User schemas."""

from typing import TYPE_CHECKING, Any

from marshmallow import EXCLUDE, Schema, fields, pre_load, validate

from ..sqla.base_model import BaseSchema
from ..sqla.schema import SafeStr
from ..utils import validate_password_length
from .user_registry import get_user_model

if TYPE_CHECKING:

    class BaseUserSchema(BaseSchema):
        pass
else:
    BaseUserSchema = get_user_model().Schema


class RoleNames(fields.List[str]):
    """Roles as names: dumped from the user's `role_names`, loaded as a list of strings."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(SafeStr(), **kwargs)

    def get_value(self, obj: Any, attr: str, *args: Any, **kwargs: Any) -> Any:
        return super().get_value(obj, "role_names", *args, **kwargs)


class UserSchema(BaseUserSchema):
    """Public user schema - extends auto-generated schema."""

    password = fields.Str(required=True, load_only=True, validate=[validate.Length(min=1), validate_password_length])
    old_password = fields.Str(
        load_only=True, load_default=None, metadata={"update_only": True}, validate=validate_password_length
    )
    roles = RoleNames(metadata={"default": []})
    is_enabled = fields.Boolean(metadata={"default": True})
    is_admin = fields.Bool(dump_only=True)
    is_superadmin = fields.Bool(dump_only=True)


class UserLoginSchema(UserSchema):
    """Schema for user login."""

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
