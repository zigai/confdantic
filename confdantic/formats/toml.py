from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from types import ModuleType
from typing import TYPE_CHECKING, Any

from confdantic.errors import InvalidKeyPathError, MalformedDocumentError
from confdantic.formats.base import RenderOptions, ValueLocation, check_nesting_depth
from confdantic.io import decode_utf8_sig
from confdantic.plan import get_model_plan
from confdantic.values import ConfigValue, serialize_value

if TYPE_CHECKING:
    from confdantic.plan import ModelPlan


def _require_tomlkit() -> ModuleType:
    try:
        import tomlkit
    except ImportError as exc:
        raise ImportError(
            "TOML writing and editing require 'tomlkit'; install with 'confdantic[toml]'"
        ) from exc

    return tomlkit


def set_comment(item: Any, comment: str) -> None:  # noqa: ANN401
    """Attach a comment, using the first table header for arrays of tables."""
    from tomlkit.items import AoT, Array, Table

    if isinstance(item, (Array, AoT)) and item and isinstance(item[0], Table):
        item[0].comment(comment)
    else:
        item.comment(comment)


def _add_plan_comments(document: Any, plan: ModelPlan[Any]) -> None:  # noqa: ANN401
    from tomlkit.items import AoT, Array, Table

    for key, spec in plan.by_key.items():
        try:
            item = document.item(key)
        except KeyError:
            continue

        comment = spec.get_comment(fmt="toml")
        if comment:
            set_comment(item, comment)

        if len(spec.nested_models) == 1:
            child_plan = get_model_plan(spec.nested_models[0])
            child = document[key]
            if isinstance(child, (Array, AoT)):
                for entry in child:
                    if isinstance(entry, Table):
                        _add_plan_comments(entry, child_plan)
            elif isinstance(child, Table):
                _add_plan_comments(child, child_plan)


def _get_child(mapping: Any, key: str) -> Any:  # noqa: ANN401
    item_getter = getattr(mapping, "item", None)
    if callable(item_getter) and isinstance(mapping, Mapping):
        return item_getter(key) if key in mapping else None

    if isinstance(mapping, Mapping):
        return mapping.get(key)

    if isinstance(mapping, list) and key.isdigit() and int(key) < len(mapping):
        return mapping[int(key)]

    return None


class TOML:
    name = "toml"
    extensions = (".toml", ".tml")

    def decode(self, data: bytes) -> Mapping[str, Any]:
        try:
            doc = tomllib.loads(decode_utf8_sig(data))
        except (tomllib.TOMLDecodeError, TypeError, ValueError, RecursionError):
            pass
        else:
            check_nesting_depth(doc, "TOML")
            return doc

        raise MalformedDocumentError("Invalid TOML document")

    def encode(
        self,
        document: Mapping[str, Any],
        *,
        plan: ModelPlan[Any] | None,
        options: RenderOptions,
    ) -> bytes:
        tomlkit = _require_tomlkit()
        serialized = _without_none(serialize_value(dict(document), options.serialize_unsupported))
        if not isinstance(serialized, dict):
            raise TypeError("TOML encoding requires a mapping")

        output = tomlkit.loads(tomlkit.dumps(serialized))
        if options.comments and plan is not None:
            _add_plan_comments(output, plan)

        return tomlkit.dumps(output).encode("utf-8")

    def locate(self, decoded: Mapping[str, Any], path: Sequence[str]) -> ValueLocation | None:
        if not path:
            return None

        current: Any = decoded
        for segment in path:
            value = _get_child(current, segment)
            if value is None:
                return None

            current = value

        as_string = getattr(current, "as_string", None)
        raw = (
            str(as_string()).strip()
            if callable(as_string) and not isinstance(current, str)
            else str(current)
        )

        return ValueLocation(None, raw)

    def edit(self, data: bytes, path: Sequence[str], value: ConfigValue) -> bytes:
        if not path:
            raise InvalidKeyPathError("Invalid empty key path")

        tomlkit = _require_tomlkit()
        try:
            doc = tomlkit.loads(decode_utf8_sig(data))
        except (tomlkit.exceptions.TOMLKitError, TypeError, ValueError, IndexError, RecursionError):
            pass
        else:
            check_nesting_depth(doc, "TOML")
            if value is None:
                return _delete_toml_key(doc, path, data, tomlkit)

            current: Any = doc
            for segment in path[:-1]:
                if segment not in current:
                    current[segment] = tomlkit.table()
                elif not isinstance(current[segment], Mapping):
                    raise InvalidKeyPathError(
                        f"Cannot traverse non-object at segment '{segment}' in key path"
                    )

                current = current[segment]

            current[path[-1]] = _without_none(serialize_value(value, serialize_unsupported=False))

            return tomlkit.dumps(doc).encode("utf-8")

        raise MalformedDocumentError("Invalid TOML document")


def _delete_toml_key(
    doc: Any,  # noqa: ANN401
    path: Sequence[str],
    original: bytes,
    tomlkit: ModuleType,
) -> bytes:
    current: Any = doc
    for segment in path[:-1]:
        if segment not in current:
            return original

        if not isinstance(current[segment], Mapping):
            raise InvalidKeyPathError(
                f"Cannot traverse non-object at segment '{segment}' in key path"
            )

        current = current[segment]

    if path[-1] in current:
        del current[path[-1]]

    return tomlkit.dumps(doc).encode("utf-8")


def _without_none(value: Any) -> Any:  # noqa: ANN401
    # TOML has no null, so unset optional values are left out.
    if isinstance(value, dict):
        return {key: _without_none(child) for key, child in value.items() if child is not None}

    if isinstance(value, (list, tuple)):
        return [_without_none(child) for child in value if child is not None]

    return value


__all__ = ["TOML"]
