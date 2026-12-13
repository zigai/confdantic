from __future__ import annotations

from typing import Any, TypeGuard

from confdantic.models.base import ModelAdapter
from confdantic.models.dataclass import DataclassAdapter
from confdantic.models.pydantic import PydanticAdapter

PYDANTIC_ADAPTER = PydanticAdapter()
DATACLASS_ADAPTER = DataclassAdapter()
ADAPTERS: tuple[ModelAdapter, ...] = (PYDANTIC_ADAPTER, DATACLASS_ADAPTER)


def adapter_for_type(model_cls: type[Any]) -> ModelAdapter:
    for adapter in ADAPTERS:
        if adapter.matches_type(model_cls):
            return adapter

    raise TypeError(f"Expected a dataclass or Pydantic BaseModel class, got {model_cls!r}")


def adapter_for_instance(instance: object) -> ModelAdapter:
    for adapter in ADAPTERS:
        if adapter.matches_instance(instance):
            return adapter

    raise TypeError(
        f"Expected a dataclass or Pydantic BaseModel instance, got {type(instance).__name__}"
    )


def is_model_type(candidate: object) -> TypeGuard[type[Any]]:
    return any(adapter.matches_type(candidate) for adapter in ADAPTERS)


def is_model_instance(instance: object) -> bool:
    return any(adapter.matches_instance(instance) for adapter in ADAPTERS)


__all__ = [
    "ADAPTERS",
    "DATACLASS_ADAPTER",
    "PYDANTIC_ADAPTER",
    "adapter_for_instance",
    "adapter_for_type",
    "is_model_instance",
    "is_model_type",
]
