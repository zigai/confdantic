from __future__ import annotations

from typing import TYPE_CHECKING, Any

from confdantic.discovery import config_edit_path
from confdantic.duration import Duration, parse_duration
from confdantic.editing import edit, set_bytes, set_key, set_keys
from confdantic.env import EnvVar, env_vars
from confdantic.errors import (
    ConfdanticError,
    ConfigError,
    ConfigValidationError,
    FileTooLargeError,
    InvalidEnvironmentValueError,
    InvalidKeyPathError,
    MalformedDocumentError,
    MultipleDocumentsError,
    NoFormatsError,
    UnknownKeyError,
    UnsupportedFormatError,
)
from confdantic.fields import config_field
from confdantic.formats.base import Format
from confdantic.keypath import KeyPath
from confdantic.loader import Contribution, load, load_with_metadata
from confdantic.persistence import init, save
from confdantic.provenance import Metadata, Origin, SourceKind, UnknownKey
from confdantic.schema import schema
from confdantic.secret import Secret

if TYPE_CHECKING:
    from confdantic.confdantic import Confdantic


def __getattr__(name: str) -> Any:  # noqa: ANN401
    if name == "Confdantic":
        try:
            from confdantic.confdantic import Confdantic as ConfdanticModel
        except ImportError as exc:
            raise ImportError(
                "'Confdantic' requires 'pydantic'; install with 'confdantic[pydantic]'"
            ) from exc

        return ConfdanticModel

    raise AttributeError(f"module 'confdantic' has no attribute {name!r}")


__all__ = [
    "Confdantic",
    "ConfdanticError",
    "ConfigError",
    "ConfigValidationError",
    "Contribution",
    "Duration",
    "EnvVar",
    "FileTooLargeError",
    "Format",
    "InvalidEnvironmentValueError",
    "InvalidKeyPathError",
    "KeyPath",
    "MalformedDocumentError",
    "Metadata",
    "MultipleDocumentsError",
    "NoFormatsError",
    "Origin",
    "Secret",
    "SourceKind",
    "UnknownKey",
    "UnknownKeyError",
    "UnsupportedFormatError",
    "config_edit_path",
    "config_field",
    "edit",
    "env_vars",
    "init",
    "load",
    "load_with_metadata",
    "parse_duration",
    "save",
    "schema",
    "set_bytes",
    "set_key",
    "set_keys",
]
