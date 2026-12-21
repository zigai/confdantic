from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from typing import Any, TypeAlias
from uuid import UUID

from confdantic.duration import Duration, format_duration, format_iso8601_duration
from confdantic.secret import is_secret_value

ConfigScalar: TypeAlias = "bool | int | float | str | PurePath | None"
ConfigValue: TypeAlias = "ConfigScalar | list[ConfigValue] | dict[str, ConfigValue]"


def to_jsonable_value(  # noqa: C901, PLR0911
    value: Any,  # noqa: ANN401
    *,
    fallback: Callable[[Any], Any] | None = None,
) -> Any:  # noqa: ANN401
    """Convert Python values into JSON/TOML/YAML-friendly primitives without requiring Pydantic."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value

    if isinstance(value, Duration):
        return format_duration(value)

    if isinstance(value, timedelta):
        return format_iso8601_duration(value)

    if isinstance(value, (datetime, date, time)):
        return value.isoformat()

    if isinstance(value, PurePath):
        return value.as_posix()

    if isinstance(value, Enum):
        return to_jsonable_value(value.value, fallback=fallback)

    if isinstance(value, UUID):
        return str(value)

    if isinstance(value, Decimal):
        return float(value)

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")

    if is_secret_value(value):
        return str(value)

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: to_jsonable_value(getattr(value, field.name), fallback=fallback)
            for field in dataclasses.fields(value)
        }

    if isinstance(value, Mapping):
        return {str(key): to_jsonable_value(item, fallback=fallback) for key, item in value.items()}

    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable_value(item, fallback=fallback) for item in value]

    if hasattr(value, "model_dump") and callable(value.model_dump):
        return to_jsonable_value(value.model_dump(mode="python"), fallback=fallback)

    if fallback is not None:
        return fallback(value)

    return value


def serialize_value(value: ConfigValue, serialize_unsupported: bool) -> ConfigValue:
    if not serialize_unsupported:
        return _encode_supported(value)

    return to_jsonable_value(value, fallback=stringify_unsupported)


def _encode_supported(value: Any) -> Any:  # noqa: ANN401
    if isinstance(value, PurePath):
        return value.as_posix()

    if isinstance(value, Mapping):
        return {key: _encode_supported(child) for key, child in value.items()}

    if isinstance(value, (list, tuple)):
        return [_encode_supported(child) for child in value]

    return value


def stringify_unsupported(value: ConfigValue) -> str:
    if isinstance(value, PurePath):
        return value.as_posix()

    return str(value)


def reveal_secrets(value: Any) -> Any:  # noqa: ANN401 - model dumps hold arbitrary values.
    """Replace ``Secret``, ``SecretStr``, and ``SecretBytes`` with their raw values."""
    if is_secret_value(value):
        return value.get_secret_value()

    if isinstance(value, dict):
        return {key: reveal_secrets(item) for key, item in value.items()}

    if isinstance(value, (list, tuple)):
        return [reveal_secrets(item) for item in value]

    return value


def json_default(value: object) -> str:
    """Encode supported path values and reject every other unsupported JSON value."""
    if isinstance(value, PurePath):
        return value.as_posix()

    raise TypeError(
        f"Object of type {type(value).__name__} is not JSON serializable; "
        "pass serialize_unsupported=True to save it as a string"
    )


__all__ = [
    "ConfigScalar",
    "ConfigValue",
    "json_default",
    "reveal_secrets",
    "serialize_value",
    "to_jsonable_value",
]
