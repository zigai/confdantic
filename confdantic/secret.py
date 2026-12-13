from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler
    from pydantic_core import CoreSchema

REDACTED_TEXT = "[REDACTED]"


class Secret:
    """Immutable secret string whose string representations are always redacted."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(f"Secret value must be a str, got {type(value).__name__}")

        self._value = value

    def get_secret_value(self) -> str:
        """Return the underlying secret string."""
        return self._value

    def __str__(self) -> str:
        return REDACTED_TEXT

    def __repr__(self) -> str:
        return f"Secret({REDACTED_TEXT!r})"

    def __bool__(self) -> bool:
        return bool(self._value)

    def __len__(self) -> int:
        return len(self._value)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Secret):
            return self._value == other._value

        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._value)

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: Any,  # noqa: ANN401 - Pydantic core schema protocol
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        del source_type, handler
        from pydantic_core import core_schema

        def validate(value: object) -> Secret:
            if isinstance(value, Secret):
                return value

            if isinstance(value, str):
                return Secret(value)

            raise ValueError("Input should be a valid string")

        return core_schema.no_info_plain_validator_function(
            validate,
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda secret: REDACTED_TEXT if isinstance(secret, Secret) else str(secret),
                when_used="json",
            ),
        )


def is_pydantic_secret_type(annotation: object) -> bool:
    pydantic = sys.modules.get("pydantic")
    if pydantic is None or not isinstance(annotation, type):
        return False

    secret_str = getattr(pydantic, "SecretStr", None)
    secret_bytes = getattr(pydantic, "SecretBytes", None)
    types = tuple(t for t in (secret_str, secret_bytes) if isinstance(t, type))
    return bool(types) and issubclass(annotation, types)


def is_pydantic_secret_value(value: object) -> bool:
    pydantic = sys.modules.get("pydantic")
    if pydantic is None:
        return False

    secret_str = getattr(pydantic, "SecretStr", None)
    secret_bytes = getattr(pydantic, "SecretBytes", None)
    types = tuple(t for t in (secret_str, secret_bytes) if isinstance(t, type))
    return bool(types) and isinstance(value, types)


def is_secret_value(value: object) -> bool:
    return isinstance(value, Secret) or is_pydantic_secret_value(value)


__all__ = [
    "Secret",
    "is_pydantic_secret_type",
    "is_pydantic_secret_value",
    "is_secret_value",
]
