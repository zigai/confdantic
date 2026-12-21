from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from confdantic.keypath import KeyPath

if TYPE_CHECKING:
    from confdantic.plan import ModelPlan


@dataclass(frozen=True, slots=True)
class FieldConstraints:
    ge: int | float | None = None
    le: int | float | None = None
    gt: int | float | None = None
    lt: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None

    @property
    def has_any(self) -> bool:
        return any(
            value is not None
            for value in (
                self.ge,
                self.le,
                self.gt,
                self.lt,
                self.min_length,
                self.max_length,
                self.pattern,
            )
        )


@dataclass(frozen=True, slots=True)
class RawFieldInfo:
    """Backend-neutral description of one declared model field."""

    name: str
    annotation: Any
    description: str | None
    required: bool
    has_default: bool
    default: Any
    default_factory: Callable[[], Any] | None
    default_factory_takes_validated_data: bool
    validation_alias: Any
    alias: str | None
    confdantic_meta: Mapping[str, Any]
    constraints: FieldConstraints
    backend_field: Any = field(default=None, repr=False, compare=False)

    def get_default_value(self, validated_data: dict[str, Any]) -> Any:  # noqa: ANN401
        if self.default_factory is not None:
            if self.default_factory_takes_validated_data:
                return self.default_factory(validated_data)  # type: ignore[call-arg]

            return self.default_factory()

        return self.default


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    loc: tuple[int | str, ...]
    msg: str
    type: str = "value_error"


class ModelValidationError(Exception):
    """Backend-neutral model or value validation error carrying structured locations."""

    def __init__(self, issues: tuple[ValidationIssue, ...]) -> None:
        self.issues = tuple(issues)
        super().__init__(f"{len(self.issues)} validation error(s)")


class ValueValidator(Protocol):
    """Compatible subset of Pydantic's TypeAdapter used for single-value validation and dumping."""

    def validate_python(
        self,
        value: Any,  # noqa: ANN401
        *,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Any:  # noqa: ANN401
        ...

    def dump_python(
        self,
        value: Any,  # noqa: ANN401
        *,
        mode: Literal["json", "python"] = "python",
        by_alias: bool = False,
        warnings: bool = True,
    ) -> Any:  # noqa: ANN401
        ...


class ModelAdapter(Protocol):
    """Backend contract for compiling, validating, and dumping a config model type."""

    def matches_type(self, candidate: object) -> bool: ...

    def matches_instance(self, instance: object) -> bool: ...

    def prepare(self, model_cls: type[Any]) -> None: ...

    def raw_fields(self, model_cls: type[Any]) -> dict[str, RawFieldInfo]: ...

    def extra_policy(self, model_cls: type[Any]) -> tuple[str, Any]: ...

    def loc_by_alias(self, model_cls: type[Any]) -> bool: ...

    def field_validator(self, raw_field: RawFieldInfo) -> ValueValidator: ...

    def type_validator(self, annotation: object) -> ValueValidator: ...

    def validate_document(
        self,
        model_cls: type[Any],
        document: Mapping[str, Any],
        plan: ModelPlan[Any],
    ) -> Any:  # noqa: ANN401
        ...

    def dump_instance(
        self,
        instance: Any,  # noqa: ANN401
        *,
        include: set[str] | None = None,
        warnings: bool = True,
    ) -> dict[str, Any]: ...

    def key_for_loc(
        self,
        plan: ModelPlan[Any],
        loc: tuple[int | str, ...],
        *,
        prefix: KeyPath = (),
    ) -> KeyPath: ...


__all__ = [
    "FieldConstraints",
    "ModelAdapter",
    "ModelValidationError",
    "RawFieldInfo",
    "ValidationIssue",
    "ValueValidator",
]
