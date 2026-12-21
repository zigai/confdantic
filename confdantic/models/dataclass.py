from __future__ import annotations

import dataclasses
import inspect
import math
import re
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import PurePath
from types import NoneType
from typing import TYPE_CHECKING, Any, Literal, get_args, get_origin, get_type_hints
from uuid import UUID

from confdantic.annotations import (
    MAPPING_ORIGINS,
    SEQUENCE_ORIGINS,
    is_annotated_origin,
    is_dataclass_model_type,
    is_literal_origin,
    is_pydantic_model_type,
    is_union_origin,
    unwrap_optional,
)
from confdantic.duration import Duration, format_duration, parse_duration
from confdantic.keypath import KeyPath
from confdantic.models.base import (
    FieldConstraints,
    ModelValidationError,
    RawFieldInfo,
    ValidationIssue,
)
from confdantic.secret import Secret

if TYPE_CHECKING:
    from confdantic.plan import ModelPlan

ISO_DURATION_PATTERN = re.compile(
    r"^(?P<sign>[+-])?P"
    r"(?:(?P<weeks>\d+(?:\.\d+)?)W)?"
    r"(?:(?P<days>\d+(?:\.\d+)?)D)?"
    r"(?:T"
    r"(?:(?P<hours>\d+(?:\.\d+)?)H)?"
    r"(?:(?P<minutes>\d+(?:\.\d+)?)M)?"
    r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?"
    r")?$"
)

TRUE_STRINGS = frozenset({"true", "1", "yes", "y", "t", "on"})
FALSE_STRINGS = frozenset({"false", "0", "no", "n", "f", "off"})


class DataclassValueValidator:
    """Single-value validator and dumper for stdlib dataclass fields and annotations."""

    def __init__(self, annotation: object, constraints: FieldConstraints) -> None:
        self.annotation = annotation
        self.constraints = constraints

    def validate_python(
        self,
        value: Any,  # noqa: ANN401
        *,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Any:  # noqa: ANN401
        del by_alias, by_name
        issues: list[ValidationIssue] = []
        result = _validate_value(self.annotation, self.constraints, value, (), issues)

        if issues:
            raise ModelValidationError(tuple(issues))

        return result

    def dump_python(
        self,
        value: Any,  # noqa: ANN401
        *,
        mode: Literal["json", "python"] = "python",
        by_alias: bool = False,
        warnings: bool = True,
    ) -> Any:  # noqa: ANN401
        del mode, by_alias, warnings
        return _dump_python_value(self.annotation, value)


class DataclassAdapter:
    """Model adapter for Python standard-library ``@dataclass`` configuration models."""

    def matches_type(self, candidate: object) -> bool:
        return is_dataclass_model_type(candidate)

    def matches_instance(self, instance: object) -> bool:
        return dataclasses.is_dataclass(instance) and not isinstance(instance, type)

    def prepare(self, model_cls: type[Any]) -> None:
        del model_cls

    def raw_fields(self, model_cls: type[Any]) -> dict[str, RawFieldInfo]:
        hints = _resolve_type_hints(model_cls)
        fields: dict[str, RawFieldInfo] = {}
        for dc_field in dataclasses.fields(model_cls):
            if not dc_field.init:
                continue

            annotation = hints.get(dc_field.name, dc_field.type)
            metadata = dict(dc_field.metadata)
            extra = metadata.get("json_schema_extra")
            raw_conf = extra.get("confdantic") if isinstance(extra, dict) else None
            confdantic_meta = dict(raw_conf) if isinstance(raw_conf, dict) else {}

            description = metadata.get("description")
            if not isinstance(description, str):
                description = None

            validation_alias = metadata.get("validation_alias")
            raw_alias = metadata.get("alias")
            alias = raw_alias if isinstance(raw_alias, str) else None

            has_default = (
                dc_field.default is not dataclasses.MISSING
                or dc_field.default_factory is not dataclasses.MISSING
            )
            default_value = None if dc_field.default is dataclasses.MISSING else dc_field.default
            default_factory = (
                None
                if dc_field.default_factory is dataclasses.MISSING
                else dc_field.default_factory
            )
            constraints = _extract_constraints(metadata, annotation)
            fields[dc_field.name] = RawFieldInfo(
                name=dc_field.name,
                annotation=annotation,
                description=description,
                required=not has_default,
                has_default=has_default,
                default=default_value,
                default_factory=default_factory,
                default_factory_takes_validated_data=False,
                validation_alias=validation_alias,
                alias=alias,
                confdantic_meta=confdantic_meta,
                constraints=constraints,
                backend_field=dc_field,
            )

        return fields

    def extra_policy(self, model_cls: type[Any]) -> tuple[str, Any]:
        policy = getattr(model_cls, "__confdantic_extra__", "ignore")
        if policy not in {"ignore", "forbid", "allow"}:
            policy = "ignore"

        return policy, Any

    def loc_by_alias(self, model_cls: type[Any]) -> bool:
        del model_cls
        return True

    def field_validator(self, raw_field: RawFieldInfo) -> DataclassValueValidator:
        return DataclassValueValidator(raw_field.annotation, raw_field.constraints)

    def type_validator(self, annotation: object) -> DataclassValueValidator:
        return DataclassValueValidator(annotation, FieldConstraints())

    def validate_document(
        self,
        model_cls: type[Any],
        document: Mapping[str, Any],
        plan: ModelPlan[Any],
    ) -> Any:  # noqa: ANN401
        if not isinstance(document, Mapping):
            raise ModelValidationError(
                (
                    ValidationIssue(
                        loc=(),
                        msg=f"Input should be a valid dictionary or instance of {model_cls.__name__}",
                        type="model_type",
                    ),
                )
            )

        issues: list[ValidationIssue] = []
        kwargs: dict[str, Any] = {}

        if plan.extra == "forbid":
            known_names = set(plan.by_key) | set(plan.by_alias) | set(plan.fields)
            issues.extend(
                ValidationIssue(
                    loc=(str(raw_key),),
                    msg="Extra inputs are not permitted",
                    type="extra_forbidden",
                )
                for raw_key in document
                if raw_key not in known_names
            )

        for name, spec in plan.fields.items():
            matched_key = next(
                (
                    candidate
                    for candidate in (spec.key, *spec.aliases, name)
                    if candidate in document
                ),
                None,
            )
            if matched_key is not None:
                raw_value = document[matched_key]
                kwargs[name] = _validate_value(
                    spec.annotation,
                    spec.constraints,
                    raw_value,
                    (spec.key,),
                    issues,
                )
            elif spec.raw_field.required:
                issues.append(
                    ValidationIssue(
                        loc=(spec.key,),
                        msg="Field required",
                        type="missing",
                    )
                )
            else:
                kwargs[name] = spec.raw_field.get_default_value(kwargs)

        if issues:
            raise ModelValidationError(tuple(issues))

        try:
            return model_cls(**kwargs)
        except (ValueError, TypeError) as exc:
            raise ModelValidationError(
                (ValidationIssue(loc=(), msg=str(exc), type="value_error"),)
            ) from exc

    def dump_instance(
        self,
        instance: Any,  # noqa: ANN401
        *,
        include: set[str] | None = None,
        warnings: bool = True,
    ) -> dict[str, Any]:
        del warnings
        dumped: dict[str, Any] = {}
        hints = _resolve_type_hints(type(instance))
        for dc_field in dataclasses.fields(instance):
            if not dc_field.init:
                continue

            if include is not None and dc_field.name not in include:
                continue

            annotation = hints.get(dc_field.name, dc_field.type)
            dumped[dc_field.name] = _dump_python_value(annotation, getattr(instance, dc_field.name))

        return dumped

    def key_for_loc(
        self,
        plan: ModelPlan[Any],
        loc: tuple[int | str, ...],
        *,
        prefix: KeyPath = (),
    ) -> KeyPath:
        return plan.key_for_loc(loc, prefix=prefix)


def _resolve_type_hints(model_cls: type[Any]) -> dict[str, Any]:
    localns: dict[str, Any] = {model_cls.__name__: model_cls}
    try:
        return get_type_hints(model_cls, localns=localns, include_extras=True)
    except (NameError, TypeError, AttributeError):
        pass

    frame = inspect.currentframe()
    try:
        while frame is not None:
            localns.update(frame.f_locals)
            frame = frame.f_back
    finally:
        del frame

    localns[model_cls.__name__] = model_cls
    try:
        return get_type_hints(model_cls, localns=localns, include_extras=True)
    except (NameError, TypeError, AttributeError, SyntaxError, ValueError):
        annotations: dict[str, Any] = {}
        for base in reversed(model_cls.__mro__):
            annotations.update(getattr(base, "__annotations__", {}))

        return annotations


def _extract_constraints(metadata: Mapping[str, Any], annotation: object) -> FieldConstraints:
    values: dict[str, Any] = {
        "ge": metadata.get("ge"),
        "le": metadata.get("le"),
        "gt": metadata.get("gt"),
        "lt": metadata.get("lt"),
        "min_length": metadata.get("min_length"),
        "max_length": metadata.get("max_length"),
        "pattern": metadata.get("pattern"),
    }
    if is_annotated_origin(get_origin(annotation)):
        for meta in get_args(annotation)[1:]:
            for key, current in values.items():
                if current is None and hasattr(meta, key):
                    candidate = getattr(meta, key)
                    if candidate is not None:
                        values[key] = candidate

    return FieldConstraints(**values)


def _dump_python_value(annotation: object, value: object) -> object:  # noqa: C901, PLR0911
    if value is None:
        return None

    inner = unwrap_optional(annotation)
    if inner is Duration and isinstance(value, timedelta):
        return format_duration(value)

    if isinstance(value, Duration):
        return format_duration(value)

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return DataclassAdapter().dump_instance(value)

    if is_pydantic_model_type(type(value)):
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            return model_dump(mode="python")

    if isinstance(value, Mapping):
        origin = get_origin(inner)
        args = get_args(inner)
        val_type = args[1] if origin in MAPPING_ORIGINS and len(args) == 2 else Any

        return {k: _dump_python_value(val_type, v) for k, v in value.items()}

    if isinstance(value, list):
        origin = get_origin(inner)
        args = get_args(inner)
        item_type = args[0] if origin in SEQUENCE_ORIGINS and args else Any

        return [_dump_python_value(item_type, item) for item in value]

    if isinstance(value, tuple):
        return tuple(_dump_python_value(Any, item) for item in value)

    if isinstance(value, (set, frozenset)):
        return type(value)(_dump_python_value(Any, item) for item in value)

    return value


def _validate_value(  # noqa: C901, PLR0911
    annotation: object,
    constraints: FieldConstraints,
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> object:
    origin = get_origin(annotation)
    if is_annotated_origin(origin):
        merged = _extract_constraints(
            {
                "ge": constraints.ge,
                "le": constraints.le,
                "gt": constraints.gt,
                "lt": constraints.lt,
                "min_length": constraints.min_length,
                "max_length": constraints.max_length,
                "pattern": constraints.pattern,
            },
            annotation,
        )
        return _validate_value(get_args(annotation)[0], merged, value, loc, issues)

    if annotation is Any or annotation is None:
        if value is not None and constraints.has_any:
            _check_constraints(value, constraints, loc, issues)

        return value

    if annotation is NoneType:
        if value is not None:
            issues.append(
                ValidationIssue(loc=loc, msg="Input should be None", type="none_required")
            )

        return None

    if is_union_origin(origin):
        result = _validate_union(get_args(annotation), constraints, value, loc, issues)
        return result

    if is_literal_origin(origin):
        return _validate_literal(annotation, value, loc, issues)

    container_origin = origin or annotation
    if container_origin in SEQUENCE_ORIGINS:
        result = _validate_sequence(annotation, container_origin, value, loc, issues)
        if result is not None and constraints.has_any:
            _check_constraints(result, constraints, loc, issues)

        return result

    if container_origin in MAPPING_ORIGINS:
        result = _validate_mapping(annotation, value, loc, issues)
        if result is not None and constraints.has_any:
            _check_constraints(result, constraints, loc, issues)

        return result

    if is_dataclass_model_type(annotation):
        return _validate_nested_dataclass(annotation, value, loc, issues)

    if is_pydantic_model_type(annotation):
        return _validate_nested_pydantic(annotation, value, loc, issues)

    coerced, ok = _coerce_scalar_type(annotation, value, loc, issues)
    if ok and coerced is not None and constraints.has_any:
        _check_constraints(coerced, constraints, loc, issues)

    return coerced


def _validate_union(
    variants: tuple[Any, ...],
    constraints: FieldConstraints,
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> object:
    if value is None and NoneType in variants:
        return None

    non_none = [arg for arg in variants if arg is not NoneType]
    if len(non_none) == 1:
        return _validate_value(non_none[0], constraints, value, loc, issues)

    ordered = _order_union_variants(non_none, value)
    variant_errors: list[list[ValidationIssue]] = []
    for variant in ordered:
        trial_issues: list[ValidationIssue] = []
        result = _validate_value(variant, constraints, value, loc, trial_issues)
        if not trial_issues:
            return result

        variant_errors.append(trial_issues)

    nested_model_errors = [
        err for err in variant_errors if any(len(item.loc) > len(loc) for item in err)
    ]
    if len(nested_model_errors) == 1:
        issues.extend(nested_model_errors[0])
    else:
        issues.append(
            ValidationIssue(
                loc=loc,
                msg="Input does not match any allowed union type",
                type="union_mismatch",
            )
        )

    return value


def _order_union_variants(variants: list[Any], value: object) -> list[Any]:
    exact: list[Any] = []
    other: list[Any] = []
    for variant in variants:
        base = unwrap_optional(variant)
        if isinstance(base, type):
            if (base is int and isinstance(value, bool)) or (
                base is timedelta and isinstance(value, Duration)
            ):
                other.append(variant)
            elif isinstance(value, base):
                exact.append(variant)
            else:
                other.append(variant)
        else:
            other.append(variant)

    return exact + other


def _validate_literal(
    annotation: object,
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> object:
    choices = _flatten_literal_args(annotation)
    for choice in choices:
        if _literal_matches(value, choice):
            return choice

    if isinstance(value, str):
        for choice in choices:
            if isinstance(choice, bool):
                parsed = _parse_bool_str(value)
                if parsed is not None and parsed is choice:
                    return choice
            elif isinstance(choice, int):
                parsed_int = _parse_int_str(value)
                if parsed_int is not None and parsed_int == choice:
                    return choice

    formatted = ", ".join(repr(choice) for choice in choices)
    issues.append(
        ValidationIssue(
            loc=loc,
            msg=f"Input should be {formatted}",
            type="literal_error",
        )
    )

    return value


def _flatten_literal_args(annotation: object) -> tuple[Any, ...]:
    values: list[Any] = []
    for arg in get_args(annotation):
        if is_literal_origin(get_origin(arg)):
            values.extend(_flatten_literal_args(arg))
        else:
            values.append(arg)

    return tuple(values)


def _literal_matches(value: object, choice: object) -> bool:
    if isinstance(value, bool) or isinstance(choice, bool):
        return type(value) is type(choice) and value == choice

    return value == choice


def _validate_sequence(
    annotation: object,
    origin: object,
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> object:
    if not isinstance(value, (list, tuple, set, frozenset)):
        issues.append(
            ValidationIssue(
                loc=loc,
                msg="Input should be a valid list",
                type="list_type",
            )
        )

        return None

    args = get_args(annotation)
    items = list(value)
    converted: list[Any] = []
    if origin is tuple and args and not (len(args) == 2 and args[1] is Ellipsis):
        if len(items) != len(args):
            issues.append(
                ValidationIssue(
                    loc=loc,
                    msg=f"Tuple should have {len(args)} item(s), got {len(items)}",
                    type="tuple_length",
                )
            )

            return None

        for index, (item, item_type) in enumerate(zip(items, args, strict=True)):
            converted.append(
                _validate_value(item_type, FieldConstraints(), item, (*loc, index), issues)
            )
    else:
        item_type = args[0] if args else Any
        for index, item in enumerate(items):
            converted.append(
                _validate_value(item_type, FieldConstraints(), item, (*loc, index), issues)
            )

    if origin is tuple:
        return tuple(converted)

    if origin is set:
        return set(converted)

    if origin is frozenset:
        return frozenset(converted)

    return converted


def _validate_mapping(
    annotation: object,
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> dict[Any, Any] | None:
    if not isinstance(value, Mapping):
        issues.append(
            ValidationIssue(
                loc=loc,
                msg="Input should be a valid dictionary",
                type="dict_type",
            )
        )

        return None

    args = get_args(annotation)
    key_type = args[0] if len(args) == 2 else Any
    val_type = args[1] if len(args) == 2 else Any
    converted: dict[Any, Any] = {}
    for raw_key, raw_val in value.items():
        key_val = _validate_value(
            key_type,
            FieldConstraints(),
            raw_key,
            (*loc, str(raw_key)),
            issues,
        )
        converted[key_val] = _validate_value(
            val_type,
            FieldConstraints(),
            raw_val,
            (*loc, str(raw_key)),
            issues,
        )

    return converted


def _validate_nested_dataclass(
    model_cls: type[Any],
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> object:
    if isinstance(value, model_cls):
        return value

    if not isinstance(value, Mapping):
        issues.append(
            ValidationIssue(
                loc=loc,
                msg=f"Input should be a valid dictionary or instance of {model_cls.__name__}",
                type="model_type",
            )
        )

        return value

    from confdantic.plan import get_model_plan

    plan = get_model_plan(model_cls)
    try:
        return plan.validate_document(value)
    except ModelValidationError as exc:
        issues.extend(
            ValidationIssue(
                loc=(*loc, *issue.loc),
                msg=issue.msg,
                type=issue.type,
            )
            for issue in exc.issues
        )
        return value


def _validate_nested_pydantic(
    model_cls: type[Any],
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> object:
    if isinstance(value, model_cls):
        return value

    from confdantic.plan import get_model_plan

    plan = get_model_plan(model_cls)
    try:
        return plan.validate_document(value)
    except ModelValidationError as exc:
        issues.extend(
            ValidationIssue(
                loc=(*loc, *issue.loc),
                msg=issue.msg,
                type=issue.type,
            )
            for issue in exc.issues
        )
        return value


def _coerce_scalar_type(  # noqa: C901, PLR0911
    annotation: object,
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if not isinstance(annotation, type):
        return value, True

    if issubclass(annotation, Secret):
        return _coerce_secret(annotation, value, loc, issues)

    if issubclass(annotation, Duration):
        return _coerce_duration(value, loc, issues)

    if issubclass(annotation, timedelta):
        return _coerce_timedelta(value, loc, issues)

    if annotation is bool:
        return _coerce_bool(value, loc, issues)

    if annotation is int:
        return _coerce_int(value, loc, issues)

    if annotation is float:
        return _coerce_float(value, loc, issues)

    if annotation is str:
        if isinstance(value, str):
            return value, True

        issues.append(
            ValidationIssue(loc=loc, msg="Input should be a valid string", type="string_type")
        )

        return value, False

    if issubclass(annotation, Enum):
        return _coerce_enum(annotation, value, loc, issues)

    if issubclass(annotation, PurePath):
        if isinstance(value, annotation):
            return value, True

        if isinstance(value, (str, PurePath)):
            return annotation(value), True

        issues.append(
            ValidationIssue(loc=loc, msg="Input should be a valid path", type="path_type")
        )

        return value, False

    if issubclass(annotation, datetime):
        return _coerce_datetime(value, loc, issues)

    if issubclass(annotation, date):
        return _coerce_date(value, loc, issues)

    if issubclass(annotation, time):
        return _coerce_time(value, loc, issues)

    if issubclass(annotation, Decimal):
        return _coerce_decimal(value, loc, issues)

    if issubclass(annotation, UUID):
        return _coerce_uuid(value, loc, issues)

    if isinstance(value, annotation):
        return value, True

    issues.append(
        ValidationIssue(
            loc=loc,
            msg=f"Input should be an instance of {annotation.__name__}",
            type="is_instance_of",
        )
    )

    return value, False


def _coerce_secret(
    annotation: type[Secret],
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, annotation):
        return value, True

    if isinstance(value, str):
        return annotation(value), True

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid string", type="string_type")
    )

    return value, False


def _coerce_duration(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, timedelta):
        return (value if isinstance(value, Duration) else Duration.from_timedelta(value)), True

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return Duration(seconds=value), True
        except (OverflowError, ValueError) as exc:
            issues.append(ValidationIssue(loc=loc, msg=str(exc), type="value_error"))
            return value, False

    if isinstance(value, str):
        try:
            return parse_duration(value), True
        except ValueError as exc:
            issues.append(ValidationIssue(loc=loc, msg=str(exc), type="value_error"))
            return value, False

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid duration", type="time_delta_type")
    )

    return value, False


def _coerce_timedelta(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, timedelta):
        return value, True

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return timedelta(seconds=value), True

    if isinstance(value, str):
        parsed = _parse_iso8601_duration(value)
        if parsed is not None:
            return parsed, True

        issues.append(
            ValidationIssue(
                loc=loc,
                msg="Input should be a valid ISO 8601 timedelta",
                type="time_delta_parsing",
            )
        )

        return value, False

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid timedelta", type="time_delta_type")
    )

    return value, False


def _parse_iso8601_duration(text: str) -> timedelta | None:
    stripped = text.strip()
    if not stripped:
        return None

    try:
        return timedelta(seconds=float(stripped))
    except ValueError:
        pass

    match = ISO_DURATION_PATTERN.match(stripped)
    if match is None:
        return None

    parts = match.groupdict()
    if all(parts[key] is None for key in ("weeks", "days", "hours", "minutes", "seconds")):
        return None

    td = timedelta(
        weeks=float(parts["weeks"] or 0),
        days=float(parts["days"] or 0),
        hours=float(parts["hours"] or 0),
        minutes=float(parts["minutes"] or 0),
        seconds=float(parts["seconds"] or 0),
    )

    return -td if parts["sign"] == "-" else td


def _coerce_bool(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, bool):
        return value, True

    if isinstance(value, int) and value in (0, 1):
        return bool(value), True

    if isinstance(value, str):
        parsed = _parse_bool_str(value)
        if parsed is not None:
            return parsed, True

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid boolean", type="bool_parsing")
    )

    return value, False


def _parse_bool_str(text: str) -> bool | None:
    normalized = text.strip().lower()
    if normalized in TRUE_STRINGS:
        return True

    if normalized in FALSE_STRINGS:
        return False

    return None


def _coerce_int(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, bool):
        issues.append(
            ValidationIssue(loc=loc, msg="Input should be a valid integer", type="int_type")
        )

        return value, False

    if isinstance(value, int):
        return value, True

    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value), True

        issues.append(
            ValidationIssue(loc=loc, msg="Input should be a valid integer", type="int_from_float")
        )

        return value, False

    if isinstance(value, str):
        parsed = _parse_int_str(value)
        if parsed is not None:
            return parsed, True

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid integer", type="int_parsing")
    )

    return value, False


def _parse_int_str(text: str) -> int | None:
    stripped = text.strip()
    if not stripped:
        return None

    try:
        return int(stripped)
    except ValueError:
        pass

    try:
        parsed_float = float(stripped)
    except ValueError:
        return None

    if math.isfinite(parsed_float) and parsed_float.is_integer():
        return int(parsed_float)

    return None


def _coerce_float(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, bool):
        issues.append(
            ValidationIssue(loc=loc, msg="Input should be a valid number", type="float_type")
        )

        return value, False

    if isinstance(value, (int, float)):
        return float(value), True

    if isinstance(value, str):
        try:
            return float(value.strip()), True
        except ValueError:
            pass

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid number", type="float_parsing")
    )

    return value, False


def _coerce_enum(
    annotation: type[Enum],
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, annotation):
        return value, True

    try:
        return annotation(value), True
    except ValueError:
        pass

    if isinstance(value, str):
        parsed_int = _parse_int_str(value)
        if parsed_int is not None:
            try:
                return annotation(parsed_int), True
            except ValueError:
                pass

    allowed = ", ".join(repr(member.value) for member in annotation)
    issues.append(ValidationIssue(loc=loc, msg=f"Input should be {allowed}", type="enum"))

    return value, False


def _coerce_datetime(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, datetime):
        return value, True

    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value), True
        except ValueError:
            pass

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid datetime", type="datetime_parsing")
    )

    return value, False


def _coerce_date(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value, True

    if isinstance(value, str):
        try:
            return date.fromisoformat(value), True
        except ValueError:
            pass

    issues.append(ValidationIssue(loc=loc, msg="Input should be a valid date", type="date_parsing"))

    return value, False


def _coerce_time(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, time):
        return value, True

    if isinstance(value, str):
        try:
            return time.fromisoformat(value), True
        except ValueError:
            pass

    issues.append(ValidationIssue(loc=loc, msg="Input should be a valid time", type="time_parsing"))

    return value, False


def _coerce_decimal(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, Decimal):
        return value, True

    if not isinstance(value, bool) and isinstance(value, (int, float, str)):
        try:
            return Decimal(str(value)), True
        except InvalidOperation:
            pass

    issues.append(
        ValidationIssue(loc=loc, msg="Input should be a valid decimal", type="decimal_parsing")
    )

    return value, False


def _coerce_uuid(
    value: object,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> tuple[Any, bool]:
    if isinstance(value, UUID):
        return value, True

    if isinstance(value, str):
        try:
            return UUID(value), True
        except ValueError:
            pass

    issues.append(ValidationIssue(loc=loc, msg="Input should be a valid UUID", type="uuid_parsing"))

    return value, False


def _check_constraints(
    value: object,
    constraints: FieldConstraints,
    loc: tuple[int | str, ...],
    issues: list[ValidationIssue],
) -> None:
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        if constraints.ge is not None and value < constraints.ge:
            issues.append(
                ValidationIssue(
                    loc=loc,
                    msg=f"Input should be greater than or equal to {constraints.ge}",
                    type="greater_than_equal",
                )
            )

        if constraints.le is not None and value > constraints.le:
            issues.append(
                ValidationIssue(
                    loc=loc,
                    msg=f"Input should be less than or equal to {constraints.le}",
                    type="less_than_equal",
                )
            )

        if constraints.gt is not None and value <= constraints.gt:
            issues.append(
                ValidationIssue(
                    loc=loc,
                    msg=f"Input should be greater than {constraints.gt}",
                    type="greater_than",
                )
            )

        if constraints.lt is not None and value >= constraints.lt:
            issues.append(
                ValidationIssue(
                    loc=loc,
                    msg=f"Input should be less than {constraints.lt}",
                    type="less_than",
                )
            )

    target = value.get_secret_value() if isinstance(value, Secret) else value
    if isinstance(target, (str, bytes, list, tuple, set, frozenset, Mapping)):
        length = len(target)
        if constraints.min_length is not None and length < constraints.min_length:
            issues.append(
                ValidationIssue(
                    loc=loc,
                    msg=f"Length should be at least {constraints.min_length}",
                    type="too_short",
                )
            )

        if constraints.max_length is not None and length > constraints.max_length:
            issues.append(
                ValidationIssue(
                    loc=loc,
                    msg=f"Length should be at most {constraints.max_length}",
                    type="too_long",
                )
            )

    if (
        constraints.pattern is not None
        and isinstance(target, str)
        and re.search(constraints.pattern, target) is None
    ):
        issues.append(
            ValidationIssue(
                loc=loc,
                msg=f"String should match pattern '{constraints.pattern}'",
                type="string_pattern_mismatch",
            )
        )


__all__ = [
    "DataclassAdapter",
    "DataclassValueValidator",
]
