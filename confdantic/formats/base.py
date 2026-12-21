from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from confdantic.errors import MalformedDocumentError

if TYPE_CHECKING:
    from confdantic.plan import ModelPlan
    from confdantic.values import ConfigValue

CommentPosition = Literal["end_of_line", "above_field"]


@dataclass(frozen=True, slots=True)
class ValueLocation:
    line: int | None
    raw_value: str


@dataclass(frozen=True, slots=True)
class RenderOptions:
    comments: bool = False
    serialize_unsupported: bool = False
    comment_position: CommentPosition = "end_of_line"
    indent: int = 4


@runtime_checkable
class Format(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def extensions(self) -> tuple[str, ...]: ...

    def decode(self, data: bytes) -> Mapping[str, Any]: ...


@runtime_checkable
class SupportsEncode(Protocol):
    def encode(
        self,
        document: Mapping[str, Any],
        *,
        plan: ModelPlan[Any] | None,
        options: RenderOptions,
    ) -> bytes: ...


@runtime_checkable
class SupportsLocate(Protocol):
    def locate(self, decoded: Mapping[str, Any], path: Sequence[str]) -> ValueLocation | None: ...


@runtime_checkable
class SupportsEdit(Protocol):
    def edit(self, data: bytes, path: Sequence[str], value: ConfigValue) -> bytes: ...


@runtime_checkable
class SupportsMergeAnchors(Protocol):
    def is_merge_anchor(self, decoded: Mapping[str, Any], path: Sequence[str]) -> bool: ...


@runtime_checkable
class EditableFormat(Format, SupportsEdit, Protocol):
    """A format that can rewrite one key while keeping the rest of the document."""


MAX_DOCUMENT_DEPTH = 256


def check_nesting_depth(document: object, format_name: str) -> None:
    """Reject documents nested beyond `MAX_DOCUMENT_DEPTH` levels."""
    stack: list[tuple[object, int]] = [(document, 0)]
    while stack:
        current, depth = stack.pop()
        if depth > MAX_DOCUMENT_DEPTH:
            raise MalformedDocumentError(
                f"{format_name} document exceeds maximum nesting depth of {MAX_DOCUMENT_DEPTH}"
            )

        if isinstance(current, Mapping):
            next_depth = depth + 1
            stack.extend((value, next_depth) for value in current.values())
        elif isinstance(current, (list, tuple)):
            next_depth = depth + 1
            stack.extend((item, next_depth) for item in current)


__all__ = [
    "MAX_DOCUMENT_DEPTH",
    "CommentPosition",
    "EditableFormat",
    "Format",
    "RenderOptions",
    "SupportsEdit",
    "SupportsEncode",
    "SupportsLocate",
    "SupportsMergeAnchors",
    "ValueLocation",
    "check_nesting_depth",
]
