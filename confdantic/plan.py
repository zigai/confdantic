from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import cache
from typing import Any, Generic, TypeVar, get_args, get_origin

from confdantic.annotations import (
    MAPPING_ORIGINS,
    SEQUENCE_ORIGINS,
    entry_type,
    extract_nested_models,
    is_mapping_type,
    is_secret_type,
    is_sequence_type,
    is_union_origin,
    literal_choices,
    unwrap_optional,
)
from confdantic.comments import CommentFormat, get_comment
from confdantic.duration import Duration, format_duration, format_iso8601_duration
from confdantic.errors import ConfdanticError, format_key
from confdantic.keypath import KeyPath
from confdantic.models.base import (
    FieldConstraints,
    ModelAdapter,
    ModelValidationError,
    RawFieldInfo,
    ValueValidator,
)
from confdantic.models.dispatch import adapter_for_type, is_model_instance, is_model_type

ALLOWED_METADATA_KEYS = frozenset({"key", "env", "secret", "cli"})
M = TypeVar("M")


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str
    key: str
    env: str | None
    env_disabled: bool
    is_secret: bool
    cli_enabled: bool
    is_sequence: bool
    is_mapping: bool
    nested_models: tuple[type[Any], ...]
    adapter: ValueValidator
    entry_type: Any
    annotation: Any
    description: str | None
    constraints: FieldConstraints
    raw_field: RawFieldInfo
    aliases: tuple[str, ...] = ()

    def get_comment(self, fmt: CommentFormat, add_choices: bool = True) -> str | None:
        return get_comment(self.raw_field, fmt=fmt, add_choices=add_choices)


@dataclass(frozen=True, slots=True)
class KeyTarget:
    """What a config key path addresses within a model."""

    known: bool
    spec: FieldSpec | None = None
    depth: int = 0
    """Segments below `spec`: a mapping key or sequence index, and anything under it."""
    secret: bool = False
    forbidden: bool = False
    """An unknown key inside a model configured with `extra="forbid"`."""
    annotation: Any = None


@dataclass(frozen=True, slots=True)
class ModelPlan(Generic[M]):
    model: type[M]
    fields: dict[str, FieldSpec]
    by_key: dict[str, FieldSpec]
    extra: str
    extra_type: Any
    """The value type of keys an `extra="allow"` model does not declare."""
    adapter: ModelAdapter
    by_alias: dict[str, FieldSpec]

    def field_for_key(self, key: str) -> FieldSpec | None:
        """Return the field declared for a config key or any secondary validation alias."""
        return self.by_key.get(key) or self.by_alias.get(key)

    def target(self, key: KeyPath) -> KeyTarget:
        if not key:
            return KeyTarget(known=False)

        return _key_target(self.model, key, None, 0, secret=False)

    def resolve(self, key: KeyPath) -> FieldSpec | None:
        """Return the field that owns a key, including keys below mapping and sequence fields."""
        return self.target(key).spec

    def known(self, key: KeyPath) -> bool:
        return self.target(key).known

    def is_secret_path(self, key: KeyPath) -> bool:
        return self.target(key).secret

    def contains_secret(self, value: object, key: KeyPath = ()) -> bool:
        stack: list[tuple[ModelPlan[Any], Any, KeyPath]] = [(self, value, key)]
        while stack:
            plan, current, current_key = stack.pop()
            if (current_key and plan.is_secret_path(current_key)) or is_secret_type(type(current)):
                return True

            if is_model_instance(current):
                inner_plan = get_model_plan(type(current))
                if any(spec.is_secret for spec in inner_plan.fields.values()):
                    return True

                stack.extend(
                    (inner_plan, getattr(current, spec.name), (spec.key,))
                    for spec in inner_plan.fields.values()
                )
            elif isinstance(current, Mapping):
                stack.extend(
                    (plan, child, (*current_key, str(name))) for name, child in current.items()
                )
            elif isinstance(current, (list, tuple, set, frozenset)):
                stack.extend(
                    (plan, child, (*current_key, str(index))) for index, child in enumerate(current)
                )

        return False

    def value_adapter(self, key: KeyPath) -> ValueValidator | None:
        """Validator for the value stored at a key, or None when the key has no fixed type."""
        target = self.target(key)
        if target.spec is None:
            return (
                self.adapter.type_validator(target.annotation)
                if target.known and target.annotation is not Any
                else None
            )

        if target.depth == 0:
            return target.spec.adapter

        return (
            self.adapter.type_validator(target.annotation) if target.annotation is not Any else None
        )

    def validate_document(self, document: Mapping[str, Any]) -> M:
        return self.adapter.validate_document(self.model, document, self)

    def validate_value(self, key: KeyPath, value: Any) -> Any:  # noqa: ANN401
        adapter = self.value_adapter(key)
        return adapter.validate_python(value, by_alias=True, by_name=True) if adapter else value

    def dump_instance(
        self,
        instance: M,
        *,
        include: set[str] | None = None,
        warnings: bool = True,
    ) -> dict[str, Any]:
        return self.adapter.dump_instance(instance, include=include, warnings=warnings)

    def keys(self) -> tuple[KeyPath, ...]:
        """Every declared key in declaration order."""
        return _declared_keys(self.model)

    def suggest(self, key: KeyPath) -> KeyPath | None:
        """Return the declared key closest to a likely typo, comparing dotted spellings."""
        target = format_key(key).casefold()
        limit = 1 + len(target) // 5
        best: KeyPath | None = None
        best_distance = limit + 1
        for candidate in self.keys():
            distance = _edit_distance(target, format_key(candidate).casefold())
            if distance < best_distance:
                best, best_distance = candidate, distance

        return best

    def unknown_keys(self, document: Mapping[str, Any]) -> list[KeyPath]:
        return _unknown_keys(self.model, document, ())

    def to_document_value_at(
        self,
        key: KeyPath,
        value: object,
        *,
        original: object = None,
    ) -> object:
        target = self.target(key)
        return _document_value(target.annotation, value, original)

    def to_document(
        self,
        dump: Mapping[str, Any],
        *,
        model: M | None = None,
    ) -> dict[str, Any]:
        """Rename field names in a Python dump result to config keys."""
        document: dict[str, Any] = {}
        for name, value in dump.items():
            spec = self.fields.get(name)
            if spec is None:
                document[name] = value
            else:
                document[spec.key] = _document_value(
                    spec.annotation,
                    value,
                    getattr(model, name) if model is not None else None,
                )

        return document

    def key_for_loc(self, loc: tuple[int | str, ...], *, prefix: KeyPath = ()) -> KeyPath:
        """Map a validation error location (field names or aliases) to a config key path."""
        annotation = self.target(prefix).annotation if prefix else self.model
        return _location_key(annotation, loc, prefix)

    def default_document(self) -> dict[str, Any]:
        """Config-keyed defaults, including nested models whose own defaults validate."""
        return _plan_defaults(self, frozenset())


def _plan_defaults(plan: ModelPlan[Any], active: frozenset[type[Any]]) -> dict[str, Any]:
    if plan.model in active:
        return {}

    active |= {plan.model}
    document: dict[str, Any] = {}
    validated: dict[str, Any] = {}
    for spec in plan.fields.values():
        info = spec.raw_field
        if info.default_factory_takes_validated_data:
            continue

        if not info.required:
            value = info.get_default_value(validated)
        elif len(spec.nested_models) == 1 and not (spec.is_sequence or spec.is_mapping):
            child = get_model_plan(spec.nested_models[0])
            document[spec.key] = _plan_defaults(child, active)
            continue
        else:
            continue

        validated[spec.name] = value
        if spec.annotation is Any or spec.entry_type is Any:
            document[spec.key] = _document_value(spec.annotation, value, value)
            continue

        if is_model_instance(value):
            document[spec.key] = _model_default_document(value, active)
            continue

        if _contains_model_instance(value):
            document[spec.key] = _container_default_document(
                spec.annotation, value, active, plan.adapter
            )
            continue

        try:
            coerced = spec.adapter.validate_python(value, by_alias=True, by_name=True)
        except ModelValidationError:
            document[spec.key] = _document_value(spec.annotation, value, value)
            continue

        validated[spec.name] = coerced
        dumped = spec.adapter.dump_python(coerced, mode="python", by_alias=False, warnings=False)
        document[spec.key] = _document_value(spec.annotation, dumped, coerced)

    return document


def _contains_model_instance(value: object) -> bool:
    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if is_model_instance(current):
            return True

        if isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            stack.extend(current)

    return False


def _model_default_document(instance: Any, active: frozenset[type[Any]]) -> dict[str, Any]:  # noqa: ANN401
    plan = get_model_plan(type(instance))
    if plan.model in active:
        return {}

    active |= {plan.model}
    document: dict[str, Any] = {}
    for spec in plan.fields.values():
        value = getattr(instance, spec.name)
        document[spec.key] = _default_entry_value(
            spec.annotation, value, spec.adapter, plan.adapter, active
        )

    model_extra = getattr(instance, "model_extra", None)
    if isinstance(model_extra, Mapping):
        for name, extra_val in model_extra.items():
            document[name] = _default_entry_value(
                plan.extra_type, extra_val, None, plan.adapter, active
            )

    return document


def _container_default_document(
    annotation: object,
    value: object,
    active: frozenset[type[Any]],
    model_adapter: ModelAdapter,
) -> object:
    inner = unwrap_optional(annotation)
    origin = get_origin(inner) or inner
    if isinstance(value, Mapping):
        item_ann = entry_type(inner) if origin in MAPPING_ORIGINS else Any
        return {
            key: _default_entry_value(item_ann, item, None, model_adapter, active)
            for key, item in value.items()
        }

    if isinstance(value, (list, tuple)):
        return [
            _default_entry_value(
                _sequence_type(inner, index) if origin in SEQUENCE_ORIGINS else Any,
                item,
                None,
                model_adapter,
                active,
            )
            for index, item in enumerate(value)
        ]

    return value


def _default_entry_value(
    annotation: object,
    value: object,
    validator: ValueValidator | None,
    model_adapter: ModelAdapter,
    active: frozenset[type[Any]],
) -> object:
    if is_model_instance(value):
        return _model_default_document(value, active)

    if _contains_model_instance(value):
        return _container_default_document(annotation, value, active, model_adapter)

    if annotation is Any or entry_type(annotation) is Any:
        return _document_value(annotation, value, value)

    resolved_validator = validator or (
        model_adapter.type_validator(annotation) if annotation is not None else None
    )
    if resolved_validator is None:
        return _document_value(annotation, value, value)

    try:
        coerced = resolved_validator.validate_python(value, by_alias=True, by_name=True)
    except ModelValidationError:
        return _document_value(annotation, value, value)

    dumped = resolved_validator.dump_python(coerced, mode="python", by_alias=False, warnings=False)
    return _document_value(annotation, dumped, coerced)


def _key_target(
    annotation: object,
    segments: KeyPath,
    spec: FieldSpec | None,
    depth: int,
    secret: bool,
) -> KeyTarget:
    while segments:
        inner = unwrap_optional(annotation)
        origin = get_origin(inner) or inner
        if is_union_origin(origin):
            targets = [_key_target(arg, segments, spec, depth, secret) for arg in get_args(inner)]
            known = next((target for target in targets if target.known), None)
            return KeyTarget(
                known=known is not None,
                spec=known.spec if known else spec,
                depth=known.depth if known else depth,
                secret=any(target.secret for target in targets),
                forbidden=any(target.forbidden for target in targets),
                annotation=known.annotation if known else None,
            )

        if inner is Any:
            return KeyTarget(
                known=True,
                spec=spec,
                depth=depth + len(segments),
                secret=secret,
                annotation=Any,
            )

        if is_model_type(inner):
            plan = get_model_plan(inner)
            field = plan.field_for_key(segments[0])
            if field is None and plan.extra == "allow":
                annotation = plan.extra_type
                segments = segments[1:]
                spec = None
                depth = 0
                continue

            if field is None:
                return KeyTarget(known=False, secret=secret, forbidden=plan.extra == "forbid")

            annotation = field.annotation
            segments = segments[1:]
            spec = field
            depth = 0
            secret = secret or field.is_secret
            continue

        if origin in MAPPING_ORIGINS:
            annotation = entry_type(inner) or Any
            segments = segments[1:]
            depth += 1
            continue

        if origin in SEQUENCE_ORIGINS and segments[0].isdigit():
            item = _sequence_type(inner, int(segments[0]))
            if item is not None:
                annotation = item
                segments = segments[1:]
                depth += 1
                continue

        return KeyTarget(known=False, spec=spec, depth=depth, secret=secret)

    return KeyTarget(known=True, spec=spec, depth=depth, secret=secret, annotation=annotation)


def _sequence_type(annotation: object, index: int) -> object:
    args = get_args(annotation)
    if not args:
        return Any

    if get_origin(annotation) is tuple and not (len(args) == 2 and args[1] is Ellipsis):
        return args[index] if index < len(args) else None

    return args[0] if args else Any


def _unknown_keys(annotation: object, value: object, prefix: KeyPath) -> list[KeyPath]:
    inner = unwrap_optional(annotation)
    origin = get_origin(inner) or inner
    if is_union_origin(origin):
        variants = [set(_unknown_keys(arg, value, prefix)) for arg in get_args(inner)]
        return sorted(set.intersection(*variants))

    if is_model_type(inner) and isinstance(value, Mapping):
        return _unknown_model_keys(get_model_plan(inner), value, prefix)

    if origin in MAPPING_ORIGINS and isinstance(value, Mapping):
        return [
            key
            for name, item in value.items()
            for key in _unknown_keys(entry_type(inner), item, (*prefix, str(name)))
        ]

    if origin in SEQUENCE_ORIGINS and isinstance(value, (list, tuple)):
        return [
            key
            for index, item in enumerate(value)
            for key in _unknown_keys(_sequence_type(inner, index), item, (*prefix, str(index)))
        ]

    return []


def _unknown_model_keys(
    plan: ModelPlan[Any],
    document: Mapping[str, Any],
    prefix: KeyPath,
) -> list[KeyPath]:
    unknown: list[KeyPath] = []
    for name, value in document.items():
        path = (*prefix, name)
        if spec := plan.field_for_key(name):
            unknown.extend(_unknown_keys(spec.annotation, value, path))
        elif plan.extra != "allow":
            unknown.append(path)

    return unknown


def _document_value(annotation: object, value: object, original: object) -> object:  # noqa: PLR0911
    if value is None:
        return None

    inner = unwrap_optional(annotation)
    if isinstance(value, Duration) or (isinstance(value, timedelta) and inner is Duration):
        return format_duration(value)

    if isinstance(value, timedelta):
        return format_iso8601_duration(value)

    origin = get_origin(inner)

    if is_model_instance(original) and isinstance(value, Mapping):
        return get_model_plan(type(original)).to_document(value, model=original)

    if is_union_origin(origin):
        return _union_document_value(get_args(inner), value, original)

    if is_model_type(inner) and isinstance(value, Mapping):
        return get_model_plan(inner).to_document(value)

    return _container_document_value(inner, value, original)


def _container_document_value(annotation: object, value: object, original: object) -> object:
    origin = get_origin(annotation) or annotation
    if origin in MAPPING_ORIGINS and isinstance(value, Mapping):
        return {
            key: _document_value(
                entry_type(annotation),
                item,
                original.get(key) if isinstance(original, Mapping) else None,
            )
            for key, item in value.items()
        }

    if origin in SEQUENCE_ORIGINS and isinstance(value, (list, tuple)):
        return [
            _document_value(
                _sequence_type(annotation, index),
                item,
                original[index]
                if isinstance(original, (list, tuple)) and index < len(original)
                else None,
            )
            for index, item in enumerate(value)
        ]

    return value


def _union_document_value(
    annotations: tuple[Any, ...],
    value: object,
    original: object,
) -> object:
    models = [arg for arg in annotations if is_model_type(arg)]
    if len(models) == len(annotations) and isinstance(value, Mapping):
        return _union_document([get_model_plan(model) for model in models], value)

    for annotation in annotations:
        inner = unwrap_optional(annotation)
        origin = get_origin(inner) or inner
        if (origin in MAPPING_ORIGINS and isinstance(value, Mapping)) or (
            origin in SEQUENCE_ORIGINS and isinstance(value, (list, tuple))
        ):
            return _document_value(annotation, value, original)

    return value


def _location_key(annotation: object, loc: tuple[int | str, ...], prefix: KeyPath) -> KeyPath:
    if not loc:
        return prefix

    inner = unwrap_optional(annotation)
    origin = get_origin(inner)
    if is_union_origin(origin):
        return _union_location_key(get_args(inner), loc, prefix)

    if is_model_type(inner):
        plan = get_model_plan(inner)
        if plan.adapter.loc_by_alias(inner):
            field = plan.field_for_key(str(loc[0])) or plan.fields.get(str(loc[0]))
        else:
            field = plan.fields.get(str(loc[0])) or plan.field_for_key(str(loc[0]))

        if field is not None:
            path = (*prefix, field.key)
            return _location_key(field.annotation, loc[1:], path)

    return _container_location_key(inner, loc, prefix)


def _union_location_key(
    annotations: tuple[Any, ...],
    loc: tuple[int | str, ...],
    prefix: KeyPath,
) -> KeyPath:
    models = [arg for arg in annotations if is_model_type(arg)]
    tagged = [
        model
        for model in models
        if model.__name__ == loc[0]
        or any(
            loc[0] in (literal_choices(spec.annotation) or ())
            for spec in get_model_plan(model).fields.values()
        )
    ]
    candidates = tagged or annotations
    tail = loc[1:]
    paths = {_location_key(candidate, tail, prefix) for candidate in candidates}

    return paths.pop() if len(paths) == 1 else prefix


def _container_location_key(
    annotation: object,
    loc: tuple[int | str, ...],
    prefix: KeyPath,
) -> KeyPath:
    segment, *rest = loc
    path = (*prefix, str(segment))
    origin = get_origin(annotation) or annotation
    if origin in MAPPING_ORIGINS:
        return _location_key(entry_type(annotation), tuple(rest), path)

    if origin in SEQUENCE_ORIGINS and isinstance(segment, int):
        return _location_key(_sequence_type(annotation, segment), tuple(rest), path)

    return (*path, *(str(item) for item in rest))


def _union_document(plans: list[ModelPlan[Any]], item: Mapping[str, Any]) -> dict[str, Any]:
    names: dict[str, str] = {}
    for plan in plans:
        for name, spec in plan.fields.items():
            if name not in item:
                continue

            if name in names and names[name] != spec.key:
                raise ConfdanticError(
                    "A union value needs its model instance to select configuration keys"
                )

            names[name] = spec.key

    return {names.get(name, name): value for name, value in item.items()}


@cache
def _declared_keys(model: type[Any]) -> tuple[KeyPath, ...]:
    keys: list[KeyPath] = []

    def walk(plan: ModelPlan[Any], prefix: KeyPath, active: frozenset[type[Any]]) -> None:
        if plan.model in active:
            return

        active |= {plan.model}
        for spec in plan.fields.values():
            path = (*prefix, spec.key)
            keys.append(path)

            if not spec.is_mapping:
                for child in spec.nested_models:
                    walk(get_model_plan(child), path, active)

    walk(get_model_plan(model), (), frozenset())

    return tuple(dict.fromkeys(keys))


def _edit_distance(a: str, b: str) -> int:
    """Optimal string alignment distance, counting an adjacent transposition as one edit."""
    rows = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        rows[i][0] = i

    for j in range(len(b) + 1):
        rows[0][j] = j

    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            substitution = rows[i - 1][j - 1] + (a[i - 1] != b[j - 1])
            rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, substitution)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)

    return rows[-1][-1]


_PLAN_CACHE: dict[type[Any], ModelPlan[Any]] = {}


def get_model_plan(model_cls: type[M]) -> ModelPlan[M]:
    cached = _PLAN_CACHE.get(model_cls)
    if cached is not None:
        return cached

    adapter = adapter_for_type(model_cls)
    adapter.prepare(model_cls)

    plan = compile_model_plan(model_cls, adapter=adapter)
    _PLAN_CACHE[model_cls] = plan

    return plan


def compile_model_plan(
    model_cls: type[M],
    *,
    adapter: ModelAdapter | None = None,
) -> ModelPlan[M]:
    resolved_adapter = adapter or adapter_for_type(model_cls)
    fields: dict[str, FieldSpec] = {}
    by_key: dict[str, FieldSpec] = {}
    by_alias: dict[str, FieldSpec] = {}
    for name, info in resolved_adapter.raw_fields(model_cls).items():
        spec = compile_field_spec(name, info, model_cls, resolved_adapter)
        if not spec.key or "." in spec.key:
            raise ConfdanticError(f"Invalid config key '{spec.key}' for field '{name}'")

        if spec.key in by_key or spec.key in by_alias:
            existing = by_key.get(spec.key) or by_alias[spec.key]
            raise ConfdanticError(
                f"Fields '{existing.name}' and '{name}' share config key '{spec.key}'"
            )

        for alias in spec.aliases:
            if not alias or "." in alias:
                raise ConfdanticError(f"Invalid config key '{alias}' for field '{name}'")

            if alias in by_key or alias in by_alias:
                existing = by_key.get(alias) or by_alias[alias]
                raise ConfdanticError(
                    f"Fields '{existing.name}' and '{name}' share config key '{alias}'"
                )

            by_alias[alias] = spec

        fields[name] = spec
        by_key[spec.key] = spec

    extra, extra_type = resolved_adapter.extra_policy(model_cls)

    return ModelPlan(
        model=model_cls,
        fields=fields,
        by_key=by_key,
        extra=extra,
        extra_type=extra_type,
        adapter=resolved_adapter,
        by_alias=by_alias,
    )


def compile_field_spec(
    name: str,
    raw_field: RawFieldInfo,
    owner_model: type[Any],
    adapter: ModelAdapter,
) -> FieldSpec:
    meta = raw_field.confdantic_meta
    for item in meta:
        if item not in ALLOWED_METADATA_KEYS:
            raise ConfdanticError(f"Unknown confdantic metadata key '{item}' on field '{name}'")

    key = meta.get("key")
    if key is not None and not isinstance(key, str):
        raise ConfdanticError(f"Field '{name}' key must be a string")

    if key is not None and raw_field.validation_alias != key:
        raise ConfdanticError(f"Field '{name}' configuration key must match its validation alias")

    resolved_key, aliases = _resolve_config_keys(name, key, raw_field)

    env = meta.get("env")
    if env is not None and env is not False and not (isinstance(env, str) and env):
        raise ConfdanticError(f"Field '{name}' env must be a variable name or False")

    cli_flag = meta.get("cli")
    if cli_flag is not None and not isinstance(cli_flag, bool):
        raise ConfdanticError(f"Field '{name}' cli must be a boolean")

    annotation = raw_field.annotation
    is_secret = bool(meta.get("secret")) or is_secret_type(annotation)
    cli_enabled = False if is_secret else (cli_flag if cli_flag is not None else True)

    return FieldSpec(
        name=name,
        key=resolved_key,
        env=env or None,
        env_disabled=env is False,
        is_secret=is_secret,
        cli_enabled=cli_enabled,
        is_sequence=is_sequence_type(annotation),
        is_mapping=is_mapping_type(annotation),
        nested_models=extract_nested_models(annotation, owner_model),
        adapter=adapter.field_validator(raw_field),
        entry_type=entry_type(annotation),
        annotation=annotation,
        description=raw_field.description,
        constraints=raw_field.constraints,
        raw_field=raw_field,
        aliases=aliases,
    )


def _resolve_config_keys(
    name: str, key: str | None, raw_field: RawFieldInfo
) -> tuple[str, tuple[str, ...]]:
    if key is not None:
        return key, ()

    validation_alias = raw_field.validation_alias
    if isinstance(validation_alias, str):
        return validation_alias, ()

    pydantic = sys.modules.get("pydantic")
    alias_choices_cls = getattr(pydantic, "AliasChoices", None) if pydantic is not None else None
    if isinstance(alias_choices_cls, type) and isinstance(validation_alias, alias_choices_cls):
        choices = tuple(choice for choice in validation_alias.choices if isinstance(choice, str))
        if choices:
            return choices[0], choices[1:]

    if isinstance(raw_field.alias, str):
        return raw_field.alias, ()

    return name, ()


__all__ = [
    "FieldSpec",
    "KeyTarget",
    "ModelPlan",
    "compile_field_spec",
    "compile_model_plan",
    "get_model_plan",
]
