from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from confdantic.annotations import is_secret_type
from confdantic.formats.base import SupportsLocate
from confdantic.keypath import KeyPath
from confdantic.plan import ModelPlan
from confdantic.provenance import REDACTED, Origin, SourceKind


def collect_origins(
    document: Mapping[str, Any],
    source: SourceKind,
    path: str | None,
    plan: ModelPlan,
    *,
    locator: SupportsLocate | None = None,
    decoded: Mapping[str, Any] | None = None,
) -> dict[KeyPath, Origin]:
    """Record an origin for every leaf of a config-keyed layer, and for each list item.

    `locator` and `decoded` supply file line numbers and literal text when the layer
    came from a file; otherwise the rendered Python value is used.
    """
    origins: dict[KeyPath, Origin] = {}
    parent_lists: dict[KeyPath, KeyPath] = {}
    stack: list[tuple[Any, KeyPath, KeyPath | None]] = [(document, (), None)]

    while stack:
        value, key, list_parent = stack.pop()
        if isinstance(value, Mapping):
            for name, child in reversed(list(value.items())):
                stack.append((child, (*key, str(name)), list_parent))

            continue

        if list_parent is not None:
            parent_lists[key] = list_parent

        is_seq = isinstance(value, (list, tuple))
        secret = (
            plan.is_secret_path(key)
            or is_secret_type(type(value))
            or (not is_seq and plan.contains_secret(value, key))
        )
        location = locator.locate(decoded, key) if locator and decoded else None
        line = location.line if location is not None else None
        raw = location.raw_value if location is not None else str(value)
        origins[key] = Origin(key, source, path, line, REDACTED if secret else raw)

        if secret:
            ancestor = list_parent
            while ancestor is not None:
                anc_origin = origins.get(ancestor)
                if anc_origin is None or anc_origin.raw_value == REDACTED:
                    break

                origins[ancestor] = Origin(
                    anc_origin.key,
                    anc_origin.source,
                    anc_origin.path,
                    anc_origin.line,
                    REDACTED,
                )
                ancestor = parent_lists.get(ancestor)

        if is_seq:
            stack.extend(
                (value[index], (*key, str(index)), key) for index in range(len(value) - 1, -1, -1)
            )

    return origins


def merge_overlay(
    accumulated: dict[str, Any],
    overlay: Mapping[str, Any],
    origins: dict[KeyPath, Origin],
    layer_origins: Mapping[KeyPath, Origin],
    plan: ModelPlan,
    prefix: KeyPath = (),
) -> None:
    """Overlay one layer: mappings merge, every other value (lists included) replaces."""
    _ = plan
    stack: list[tuple[dict[str, Any], Mapping[str, Any], KeyPath]] = [
        (accumulated, overlay, prefix)
    ]
    while stack:
        target, layer, current_prefix = stack.pop()
        for name, value in layer.items():
            key = (*current_prefix, name)
            if key in layer_origins:
                origins[key] = layer_origins[key]

            if isinstance(value, Mapping):
                if not isinstance(target.get(name), dict):
                    target[name] = {}
                    origins.pop(key, None)
                    _drop_descendants(key, origins)

                stack.append((target[name], value, key))
                continue

            target[name] = list(value) if isinstance(value, list) else value
            _drop_descendants(key, origins)

            if isinstance(value, list):
                origins.update(
                    {
                        item: origin
                        for item, origin in layer_origins.items()
                        if _is_descendant(item, key)
                    }
                )


def _drop_descendants(key: KeyPath, origins: dict[KeyPath, Origin]) -> None:
    for descendant in [name for name in origins if _is_descendant(name, key)]:
        del origins[descendant]


def _is_descendant(key: KeyPath, ancestor: KeyPath) -> bool:
    return len(key) > len(ancestor) and key[: len(ancestor)] == ancestor


__all__ = ["collect_origins", "merge_overlay"]
