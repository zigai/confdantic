from __future__ import annotations

from typing import Any, Literal

from confdantic.annotations import literal_choices

CommentFormat = Literal["json", "yaml", "toml"]
_LINE_BREAKS = ("\r", "\n", "\x85", "\u2028", "\u2029")


def sanitize_comment(comment: str) -> str:
    cleaned: list[str] = []
    for char in comment:
        if char in _LINE_BREAKS:
            cleaned.append(" ")
            continue

        code = ord(char)
        if (code < 0x20 and code != 0x09) or (0x7F <= code <= 0x9F) or (0xD800 <= code <= 0xDFFF):
            cleaned.append(f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}")
            continue

        cleaned.append(char)

    return "".join(cleaned)


def get_comment(
    field: Any,  # noqa: ANN401
    fmt: CommentFormat,
    add_choices: bool = True,
) -> str | None:
    """Build a field comment from its description and documented literal choices."""
    annotation = getattr(field, "annotation", None)
    description = getattr(field, "description", None)
    choices = literal_choices(annotation) if add_choices else None
    formatted_choices: list[str] = []
    if choices:
        for choice in choices:
            if choice is None:
                if fmt in ("json", "yaml"):
                    formatted_choices.append("null")
            else:
                formatted_choices.append(str(choice))

    choices_comment = "choices: " + ", ".join(formatted_choices) if formatted_choices else None
    if not description:
        return sanitize_comment(choices_comment) if choices_comment else None

    comment = description
    if choices_comment:
        comment += " | " + choices_comment

    return sanitize_comment(comment)


__all__ = ["CommentFormat", "get_comment", "sanitize_comment"]
