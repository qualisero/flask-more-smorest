"""Utility functions for Flask-Smorest CRUD operations.

This module provides common utility functions for password hashing
and string case conversion.
"""

import functools
import re

import bcrypt
from marshmallow import ValidationError


def validate_password_length(value: str) -> None:
    """Raise ValidationError when the password exceeds bcrypt's 72-byte limit."""
    if len(value.encode("utf-8")) > 72:
        raise ValidationError("Password cannot be longer than 72 bytes.")


def hash_password(password: str) -> str:
    """Generate a secure bcrypt hash for a password.

    Example:
        >>> check_password("secret", hash_password("secret"))
        True
    """
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode()


def check_password(password: str, password_hash: str | None) -> bool:
    """Check if a password matches a bcrypt hash.

    Returns:
        True if the password matches the hash, False otherwise (also when there is no hash)
    """
    if not isinstance(password, str) or password_hash is None:
        return False
    encoded = password.encode("utf-8")
    # bcrypt 4 silently truncates at 72 bytes; bcrypt 5 raises. Reject explicitly on both.
    if len(encoded) > 72:
        return False
    try:
        return bcrypt.checkpw(encoded, password_hash.encode("utf-8"))
    except ValueError:
        return False


@functools.cache
def dummy_hash() -> str:
    """Hash to check against when no user matches, so both login failures take as long."""
    return hash_password("dummy-password")


def convert_snake_to_camel(word: str) -> str:
    """Convert snake_case string to CamelCase.

    Args:
        word: Snake case string to convert

    Returns:
        CamelCase version of the input string

    Example:
        >>> convert_snake_to_camel("user_profile")
        'UserProfile'
        >>> convert_snake_to_camel("simple")
        'simple'
    """
    if "_" not in word:
        return word
    return "".join(x.capitalize() or "_" for x in word.split("_"))


def convert_camel_to_snake(word: str) -> str:
    """Convert CamelCase string to snake_case.

    Args:
        word: CamelCase string to convert

    Returns:
        snake_case version of the input string

    Example:
        >>> convert_camel_to_snake("UserProfile")
        'user_profile'
        >>> convert_camel_to_snake("APIKey")
        'api_key'
    """
    s1 = re.sub("(.)([A-Z][a-z]+)", r"\1_\2", word)
    return re.sub("([a-z0-9])([A-Z])", r"\1_\2", s1).lower()
