from __future__ import annotations

import sys
from collections.abc import Mapping
from copy import copy
from functools import cache
from typing import TYPE_CHECKING, Annotated, Any, Literal

from confdantic.annotations import entry_type, is_pydantic_model_type
from confdantic.keypath import KeyPath
from confdantic.models.base import (
    FieldConstraints,
    ModelValidationError,
    RawFieldInfo,
    ValidationIssue,
)

if TYPE_CHECKING:
    from pydantic import TypeAdapter, ValidationError
    from pydantic.fields import FieldInfo

    from confdantic.plan import ModelPlan


class PydanticValueValidator:
    """Wrapper around ``pydantic.TypeAdapter`` that translates errors to ``ModelValidationError``."""

    def __init__(self, adapter: TypeAdapter[Any]) -> None:
        self._adapter = adapter

    def validate_python(
        self,
        value: Any,  # noqa: ANN401
        *,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Any:  # noqa: ANN401
        from pydantic import ValidationError

        try:
            return self._adapter.validate_python(value, by_alias=by_alias, by_name=by_name)
        except ValidationError as exc:
            raise _to_model_validation_error(exc) from exc

    def dump_python(
        self,
        value: Any,  # noqa: ANN401
        *,
        mode: Literal["json", "python"] = "python",
        by_alias: bool = False,
        warnings: bool = True,
    ) -> Any:  # noqa: ANN401
        return self._adapter.dump_python(
            value,
            mode=mode,
            by_alias=by_alias,
            warnings=warnings,
        )


class PydanticAdapter:
    """Model adapter for Pydantic v2 ``BaseModel`` configuration models."""

    def matches_type(self, candidate: object) -> bool:
        return is_pydantic_model_type(candidate)

    def matches_instance(self, instance: object) -> bool:
        pydantic = sys.modules.get("pydantic")
        if pydantic is None:
            return False

        base_model = getattr(pydantic, "BaseModel", None)

        return isinstance(base_model, type) and isinstance(instance, base_model)

    def prepare(self, model_cls: type[Any]) -> None:
        model_cls.model_rebuild()

    def raw_fields(self, model_cls: type[Any]) -> dict[str, RawFieldInfo]:
        from pydantic_core import PydanticUndefined

        fields: dict[str, RawFieldInfo] = {}

        for name, info in model_cls.model_fields.items():
            extra = info.json_schema_extra
            raw_conf = extra.get("confdantic") if isinstance(extra, dict) else None
            confdantic_meta = dict(raw_conf) if isinstance(raw_conf, dict) else {}
            default_value = None if info.default is PydanticUndefined else info.default
            fields[name] = RawFieldInfo(
                name=name,
                annotation=info.annotation,
                description=info.description,
                required=info.is_required(),
                has_default=not info.is_required(),
                default=default_value,
                default_factory=info.default_factory,
                default_factory_takes_validated_data=bool(
                    info.default_factory_takes_validated_data
                ),
                validation_alias=info.validation_alias,
                alias=info.alias,
                confdantic_meta=confdantic_meta,
                constraints=_extract_pydantic_constraints(info),
                backend_field=info,
            )

        return fields

    def extra_policy(self, model_cls: type[Any]) -> tuple[str, Any]:
        extra = model_cls.model_config.get("extra", "ignore")
        policy = extra if isinstance(extra, str) else "ignore"
        return policy, _extra_type(model_cls)

    def loc_by_alias(self, model_cls: type[Any]) -> bool:
        return bool(model_cls.model_config.get("loc_by_alias", True))

    def field_validator(self, raw_field: RawFieldInfo) -> PydanticValueValidator:
        return PydanticValueValidator(_field_type_adapter(raw_field.backend_field))

    def type_validator(self, annotation: object) -> PydanticValueValidator:
        return PydanticValueValidator(_cached_type_adapter(annotation))

    def validate_document(
        self,
        model_cls: type[Any],
        document: Mapping[str, Any],
        plan: ModelPlan[Any],
    ) -> Any:  # noqa: ANN401
        del plan
        from pydantic import ValidationError

        try:
            return model_cls.model_validate(document, by_alias=True, by_name=True)
        except ValidationError as exc:
            raise _to_model_validation_error(exc) from exc

    def dump_instance(
        self,
        instance: Any,  # noqa: ANN401
        *,
        include: set[str] | None = None,
        warnings: bool = True,
    ) -> dict[str, Any]:
        return instance.model_dump(mode="python", include=include, warnings=warnings)

    def key_for_loc(
        self,
        plan: ModelPlan[Any],
        loc: tuple[int | str, ...],
        *,
        prefix: KeyPath = (),
    ) -> KeyPath:
        return plan.key_for_loc(loc, prefix=prefix)


def _to_model_validation_error(exc: ValidationError) -> ModelValidationError:
    issues = tuple(
        ValidationIssue(
            loc=tuple(error["loc"]),
            msg=str(error["msg"]),
            type=str(error.get("type", "value_error")),
        )
        for error in exc.errors()
    )
    return ModelValidationError(issues)


def _extract_pydantic_constraints(field_info: FieldInfo) -> FieldConstraints:
    values: dict[str, Any] = {
        "ge": None,
        "le": None,
        "gt": None,
        "lt": None,
        "min_length": None,
        "max_length": None,
        "pattern": None,
    }
    for meta in field_info.metadata:
        for key, current in values.items():
            if current is None and hasattr(meta, key):
                candidate = getattr(meta, key)
                if candidate is not None:
                    values[key] = candidate

    return FieldConstraints(**values)


def _field_type_adapter(field_info: FieldInfo) -> TypeAdapter[Any]:
    from pydantic import TypeAdapter
    from pydantic_core import PydanticUndefined

    if field_info.annotation is None:
        return TypeAdapter(Any)

    constraints = copy(field_info)
    constraints.default = PydanticUndefined
    constraints.default_factory = None
    constraints.alias = None
    constraints.validation_alias = None
    constraints.serialization_alias = None
    constraints.init = None
    constraints.init_var = None
    constraints.kw_only = None

    return TypeAdapter(Annotated[field_info.annotation, constraints])


@cache
def _cached_type_adapter(annotation: Any) -> TypeAdapter[Any]:  # noqa: ANN401
    from pydantic import TypeAdapter

    return TypeAdapter(annotation)


def _extra_type(model_cls: type[Any]) -> Any:  # noqa: ANN401
    for owner in model_cls.__mro__[:-1]:
        annotation = getattr(owner, "__annotations__", {}).get("__pydantic_extra__")
        if annotation is None:
            continue

        if isinstance(annotation, str):
            namespace = vars(sys.modules[owner.__module__])
            annotation = eval(annotation, namespace, dict(vars(owner)))  # noqa: S307

        return entry_type(annotation) or Any

    return Any


__all__ = [
    "PydanticAdapter",
    "PydanticValueValidator",
]
