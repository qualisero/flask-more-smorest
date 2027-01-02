import enum
from collections.abc import Mapping
from typing import Any


class BaseRoleEnum(enum.StrEnum):
    """Default user role enumeration.

    Values are uppercase for backward compatibility with applications
    expecting uppercase role strings.
    """

    SUPERADMIN = "SUPERADMIN"
    ADMIN = "ADMIN"
    USER = "USER"


def known_roles(config: Mapping[str, Any]) -> tuple[str, ...]:
    """The role names in config `ROLES`, in upper case; by default those of `BaseRoleEnum`."""
    return tuple(str(name).upper() for name in config.get("ROLES", BaseRoleEnum.__members__))
