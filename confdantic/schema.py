from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from types import NoneType
from typing import Any, get_args, get_origin
from uuid import UUID

from confdantic.annotations import (
    MAPPING_ORIGINS,
    SEQUENCE_ORIGINS,
    is_annotated_origin,
    is_literal_origin,
    is_pydantic_model_type,
    is_union_origin,
    literal_choices,
)
from confdantic.duration import Duration
from confdantic.models.base import FieldConstraints
from confdantic.models.dispatch import is_model_type
from confdantic.plan import FieldSpec, ModelPlan, get_model_plan
from confdantic.secret import Secret
from confdantic.values import to_jsonable_value


def schema(
    model_type: type[Any],
    *,
    schema_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Generate a JSON Schema for a sparse configuration layer, using config keys."""
    if is_pydantic_model_type(model_type):
        result = _pydantic_schema(model_type)
    else:
        result = _dataclass_schema(model_type)

    if "$schema" not in get_model_plan(model_type).by_key:
        if "$ref" in result:
            definition = result["$defs"][result.pop("$ref").split("/")[-1]]
            result = {**definition, **result}

        result["properties"] = {**result.get("properties", {}), "$schema": {"type": "string"}}

    if schema_id is not None:
        result["$id"] = schema_id

    if title is not None:
        result["title"] = title

    return result


def _pydantic_schema(model_type: type[Any]) -> dict[str, Any]:
    from pydantic import BaseModel
    from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
    from pydantic_core import core_schema

    class ConfigSchema(GenerateJsonSchema):
        def tagged_union_schema(self, schema: core_schema.TaggedUnionSchema) -> JsonSchemaValue:
            result = super().tagged_union_schema(schema)
            if "oneOf" in result:
                result["anyOf"] = result.pop("oneOf")

            result.pop("discriminator", None)

            return result

        def model_schema(self, schema: core_schema.ModelSchema) -> JsonSchemaValue:
            result = super().model_schema(schema)
            model = schema["cls"]
            if not issubclass(model, BaseModel):
                return result

            plan = get_model_plan(model)
            properties = result.get("properties", {})
            renamed = {}
            for name, node in properties.items():
                spec = plan.fields.get(name)
                if spec is None:
                    renamed[name] = node
                    continue

                if isinstance(node, dict):
                    node.pop("confdantic", None)
                    if (
                        spec.is_secret
                        or _contains_secret_model(spec.nested_models, frozenset())
                        or (
                            spec.raw_field.has_default
                            and plan.contains_secret(spec.raw_field.default, (spec.key,))
                        )
                    ):
                        node.pop("default", None)

                renamed[spec.key] = node

            result["properties"] = renamed
            result.pop("required", None)

            return result

    model_type.model_rebuild()

    return model_type.model_json_schema(
        by_alias=False, mode="validation", schema_generator=ConfigSchema
    )


def _dataclass_schema(model_type: type[Any]) -> dict[str, Any]:
    defs: dict[str, dict[str, Any]] = {}
    root = _model_object_schema(get_model_plan(model_type), defs, frozenset())
    if defs:
        root["$defs"] = defs

    return root


def _model_object_schema(
    plan: ModelPlan[Any],
    defs: dict[str, dict[str, Any]],
    active: frozenset[type[Any]],
) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    for spec in plan.fields.values():
        properties[spec.key] = _field_schema(plan, spec, defs, active | {plan.model})

    result: dict[str, Any] = {
        "title": plan.model.__name__,
        "type": "object",
        "properties": properties,
    }
    if plan.extra == "forbid":
        result["additionalProperties"] = False

    return result


def _field_schema(
    plan: ModelPlan[Any],
    spec: FieldSpec,
    defs: dict[str, dict[str, Any]],
    active: frozenset[type[Any]],
) -> dict[str, Any]:
    node = _type_schema(spec.annotation, defs, active)
    if spec.description:
        node["description"] = spec.description

    _apply_constraints(node, spec.constraints)

    has_secret = (
        spec.is_secret
        or _contains_secret_model(spec.nested_models, frozenset())
        or (
            spec.raw_field.has_default and plan.contains_secret(spec.raw_field.default, (spec.key,))
        )
    )
    if spec.raw_field.has_default and spec.raw_field.default_factory is None and not has_secret:
        node["default"] = to_jsonable_value(spec.raw_field.default)

    return node


def _apply_constraints(node: dict[str, Any], constraints: FieldConstraints) -> None:
    if constraints.ge is not None:
        node["minimum"] = constraints.ge

    if constraints.le is not None:
        node["maximum"] = constraints.le

    if constraints.gt is not None:
        node["exclusiveMinimum"] = constraints.gt

    if constraints.lt is not None:
        node["exclusiveMaximum"] = constraints.lt

    if constraints.min_length is not None:
        key = "minItems" if node.get("type") == "array" else "minLength"
        node[key] = constraints.min_length

    if constraints.max_length is not None:
        key = "maxItems" if node.get("type") == "array" else "maxLength"
        node[key] = constraints.max_length

    if constraints.pattern is not None:
        node["pattern"] = constraints.pattern


def _type_schema(  # noqa: C901, PLR0911
    annotation: Any,  # noqa: ANN401
    defs: dict[str, dict[str, Any]],
    active: frozenset[type[Any]],
) -> dict[str, Any]:
    origin = get_origin(annotation)
    if is_annotated_origin(origin):
        return _type_schema(get_args(annotation)[0], defs, active)

    if annotation is Any or annotation is None:
        return {}

    if annotation is NoneType:
        return {"type": "null"}

    if is_literal_origin(origin):
        choices = literal_choices(annotation) or ()
        return {"enum": [to_jsonable_value(choice) for choice in choices]}

    if is_union_origin(origin):
        return {"anyOf": [_type_schema(arg, defs, active) for arg in get_args(annotation)]}

    container_origin = origin or annotation
    if container_origin in SEQUENCE_ORIGINS:
        args = get_args(annotation)
        if container_origin is tuple and args and not (len(args) == 2 and args[1] is Ellipsis):
            return {
                "type": "array",
                "prefixItems": [_type_schema(arg, defs, active) for arg in args],
                "minItems": len(args),
                "maxItems": len(args),
            }

        item_schema = _type_schema(args[0], defs, active) if args else {}
        node: dict[str, Any] = {"type": "array", "items": item_schema}
        if container_origin in (set, frozenset):
            node["uniqueItems"] = True

        return node

    if container_origin in MAPPING_ORIGINS:
        args = get_args(annotation)
        val_schema = _type_schema(args[1], defs, active) if len(args) == 2 else {}
        return {"type": "object", "additionalProperties": val_schema}

    if is_model_type(annotation):
        name = annotation.__name__
        if name not in defs and annotation not in active:
            defs[name] = _model_object_schema(get_model_plan(annotation), defs, active)

        return {"$ref": f"#/$defs/{name}"}

    if not isinstance(annotation, type):
        return {}

    if issubclass(annotation, Secret):
        return {"type": "string", "format": "password"}

    if issubclass(annotation, Duration):
        return {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "number"}]}

    if issubclass(annotation, timedelta):
        return {"type": "string", "format": "duration"}

    if annotation is bool:
        return {"type": "boolean"}

    if annotation is int:
        return {"type": "integer"}

    if annotation is float or issubclass(annotation, Decimal):
        return {"type": "number"}

    if annotation is str:
        return {"type": "string"}

    if issubclass(annotation, PurePath):
        return {"type": "string", "format": "path"}

    if issubclass(annotation, datetime):
        return {"type": "string", "format": "date-time"}

    if issubclass(annotation, date):
        return {"type": "string", "format": "date"}

    if issubclass(annotation, time):
        return {"type": "string", "format": "time"}

    if issubclass(annotation, UUID):
        return {"type": "string", "format": "uuid"}

    if issubclass(annotation, Enum):
        return {"enum": [to_jsonable_value(member.value) for member in annotation]}

    return {}


def _contains_secret_model(models: tuple[type[Any], ...], active: frozenset[type[Any]]) -> bool:
    for model in models:
        if model in active:
            continue

        plan = get_model_plan(model)
        if any(
            spec.is_secret or _contains_secret_model(spec.nested_models, active | {model})
            for spec in plan.fields.values()
        ):
            return True

    return False


__all__ = ["schema"]
