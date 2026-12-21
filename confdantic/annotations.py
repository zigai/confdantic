from __future__ import annotations

import dataclasses
import sys
from collections.abc import Mapping, Sequence
from types import NoneType, UnionType
from typing import (
    Annotated,
    Any,
    ForwardRef,
    Literal,
    TypeAlias,
    TypeGuard,
    Union,
    get_args,
    get_origin,
)

from confdantic.secret import Secret, is_pydantic_secret_type
from confdantic.values import ConfigValue

AnnotationValue: TypeAlias = "ConfigValue | type | None"

SEQUENCE_ORIGINS: tuple[Any, ...] = (list, Sequence, set, frozenset, tuple)
MAPPING_ORIGINS: tuple[Any, ...] = (dict, Mapping)


def is_union_origin(origin: object) -> bool:
    return origin is Union or origin is UnionType


def is_annotated_origin(origin: object) -> bool:
    return origin is Annotated


def is_literal_origin(origin: object) -> bool:
    return origin is Literal


def is_forward_ref(value: object) -> bool:
    return isinstance(value, ForwardRef)


def is_pydantic_model_type(value: object) -> TypeGuard[type[Any]]:
    if not isinstance(value, type):
        return False

    pydantic = sys.modules.get("pydantic")
    if pydantic is None:
        return False

    base_model = getattr(pydantic, "BaseModel", None)

    return isinstance(base_model, type) and issubclass(value, base_model)


def is_dataclass_model_type(value: object) -> TypeGuard[type[Any]]:
    return isinstance(value, type) and dataclasses.is_dataclass(value)


def is_supported_model_type(value: object) -> TypeGuard[type[Any]]:
    return is_pydantic_model_type(value) or is_dataclass_model_type(value)


def unwrap_optional(annotation: object) -> object:
    """Strip ``Annotated`` and ``X | None`` wrappers that do not change a field's shape."""
    origin = get_origin(annotation)
    if is_annotated_origin(origin):
        return unwrap_optional(get_args(annotation)[0])

    if is_union_origin(origin):
        args = tuple(arg for arg in get_args(annotation) if arg is not NoneType)
        return unwrap_optional(args[0]) if len(args) == 1 else annotation

    return annotation


def extract_nested_models(  # noqa: C901
    annotation: object,
    owner_model: type[Any] | None = None,
) -> tuple[type[Any], ...]:
    """Return every model reachable through unions, sequences, and mapping values."""
    models: list[type[Any]] = []

    def collect(value: object) -> None:  # noqa: C901
        if isinstance(value, str):
            if owner_model is not None and value == owner_model.__name__:
                models.append(owner_model)

            return

        if isinstance(value, ForwardRef):
            collect(value.__forward_arg__)
            return

        origin = get_origin(value)
        if is_annotated_origin(origin):
            collect(get_args(value)[0])
        elif is_union_origin(origin) or origin in SEQUENCE_ORIGINS:
            for arg in get_args(value):
                if arg is not NoneType and arg is not Ellipsis:
                    collect(arg)
        elif origin in MAPPING_ORIGINS:
            args = get_args(value)
            if len(args) > 1:
                collect(args[1])
        elif isinstance(value, type) and is_supported_model_type(value):
            models.append(value)

    collect(annotation)

    return tuple(dict.fromkeys(models))


def is_sequence_type(annotation: object) -> bool:
    inner = unwrap_optional(annotation)
    return (get_origin(inner) or inner) in SEQUENCE_ORIGINS


def is_mapping_type(annotation: object) -> bool:
    inner = unwrap_optional(annotation)
    return (get_origin(inner) or inner) in MAPPING_ORIGINS


def entry_type(annotation: object) -> object:
    """Return the value type of a mapping or homogeneous sequence annotation."""
    inner = unwrap_optional(annotation)
    origin = get_origin(inner) or inner
    args = get_args(inner)
    if origin in MAPPING_ORIGINS:
        return Any if not args else (args[1] if len(args) == 2 else None)

    if origin is tuple:
        return Any if not args else (args[0] if len(args) == 2 and args[1] is Ellipsis else None)

    if origin in SEQUENCE_ORIGINS:
        return Any if not args else (args[0] if len(args) == 1 else None)

    return None


def is_secret_type(annotation: object) -> bool:
    if get_origin(annotation) is not None:
        return any(is_secret_type(arg) for arg in get_args(annotation))

    if isinstance(annotation, type) and issubclass(annotation, Secret):
        return True

    return is_pydantic_secret_type(annotation)


def _literal_values(annotation: object) -> tuple[Any, ...]:
    values: list[Any] = []
    for arg in get_args(annotation):
        if is_literal_origin(get_origin(arg)):
            values.extend(_literal_values(arg))
        else:
            values.append(arg)

    return tuple(values)


def literal_choices(annotation: object) -> tuple[Any, ...] | None:
    """Return choices from a literal or union of literals, including an optional null choice."""
    origin = get_origin(annotation)
    if is_annotated_origin(origin):
        return literal_choices(get_args(annotation)[0])

    if is_literal_origin(origin):
        return _literal_values(annotation)

    if not is_union_origin(origin):
        return None

    args = get_args(annotation)
    choices: list[Any] = []
    for arg in args:
        if arg is NoneType:
            continue

        if is_annotated_origin(get_origin(arg)):
            arg = get_args(arg)[0]

        if not is_literal_origin(get_origin(arg)):
            return None

        choices.extend(_literal_values(arg))

    if NoneType in args:
        choices.append(None)

    return tuple(choices)


__all__ = [
    "MAPPING_ORIGINS",
    "SEQUENCE_ORIGINS",
    "AnnotationValue",
    "entry_type",
    "extract_nested_models",
    "is_annotated_origin",
    "is_dataclass_model_type",
    "is_forward_ref",
    "is_literal_origin",
    "is_mapping_type",
    "is_pydantic_model_type",
    "is_secret_type",
    "is_sequence_type",
    "is_supported_model_type",
    "is_union_origin",
    "literal_choices",
    "unwrap_optional",
]
