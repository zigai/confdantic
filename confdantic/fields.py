from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any, Literal

_DATACLASS_FIELD_KWARGS = frozenset({"init", "repr", "compare", "hash", "kw_only"})


def config_field(  # noqa: C901
    default: Any = dataclasses.MISSING,  # noqa: ANN401 - default can be any type
    *,
    default_factory: Callable[[], Any] | Any = dataclasses.MISSING,  # noqa: ANN401
    key: str | None = None,
    env: str | Literal[False] | None = None,
    secret: bool = False,
    cli: bool | None = None,
    description: str | None = None,
    help: str | None = None,  # noqa: A002
    min: int | float | None = None,  # noqa: A002
    max: int | float | None = None,  # noqa: A002
    pattern: str | None = None,
    min_length: int | None = None,
    max_length: int | None = None,
    **field_options: Any,  # noqa: ANN401
) -> Any:  # noqa: ANN401 - allows direct field assignment in dataclasses and Pydantic models
    """Declare a configuration field usable in both ``@dataclass`` and Pydantic ``BaseModel``.

    ``key`` sets the external file key and validation alias. ``env`` names the field's
    environment variable; ``False`` disables environment binding. ``cli=False`` omits the
    field from CLI flag exposure (secrets default to ``cli=False``).
    """
    if description is not None and help is not None and description != help:
        raise ValueError("description and help cannot both be set to different values")

    resolved_description = description if description is not None else help

    if min is not None:
        if "ge" in field_options and field_options["ge"] != min:
            raise ValueError("min and ge cannot both be set to different values")

        field_options["ge"] = min

    if max is not None:
        if "le" in field_options and field_options["le"] != max:
            raise ValueError("max and le cannot both be set to different values")

        field_options["le"] = max

    if pattern is not None:
        field_options["pattern"] = pattern

    if min_length is not None:
        field_options["min_length"] = min_length

    if max_length is not None:
        field_options["max_length"] = max_length

    if key is not None:
        for option in ("validation_alias", "alias"):
            if option in field_options and field_options[option] != key:
                raise ValueError(f"{option} must match the configuration key")

        field_options["validation_alias"] = key

    confdantic_meta: dict[str, Any] = {"key": key, "env": env, "secret": secret}
    if cli is not None:
        confdantic_meta["cli"] = cli

    extra = field_options.get("json_schema_extra")
    if callable(extra):
        raise TypeError("Cannot merge confdantic metadata into callable json_schema_extra")

    if isinstance(extra, dict):
        if "confdantic" in extra:
            raise ValueError(
                "Preexisting 'confdantic' namespace in json_schema_extra is not allowed"
            )

        merged_extra = dict(extra)
        merged_extra["confdantic"] = confdantic_meta
    elif extra is None:
        merged_extra = {"confdantic": confdantic_meta}
    else:
        raise TypeError(f"Unsupported json_schema_extra type: {type(extra).__name__}")

    field_options["json_schema_extra"] = merged_extra

    if resolved_description is not None:
        field_options["description"] = resolved_description

    dc_kwargs: dict[str, Any] = {}
    metadata: dict[str, Any] = {}
    for opt_name, opt_val in field_options.items():
        if opt_name in _DATACLASS_FIELD_KWARGS:
            dc_kwargs[opt_name] = opt_val
        else:
            metadata[opt_name] = opt_val

    has_factory = default_factory is not dataclasses.MISSING

    if default is ...:
        default = dataclasses.MISSING

    if has_factory:
        if default is not dataclasses.MISSING:
            raise ValueError("cannot specify both default and default_factory")

        return dataclasses.field(default_factory=default_factory, metadata=metadata, **dc_kwargs)

    if default is dataclasses.MISSING:
        return dataclasses.field(metadata=metadata, **dc_kwargs)

    return dataclasses.field(default=default, metadata=metadata, **dc_kwargs)


__all__ = ["config_field"]
