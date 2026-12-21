from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler
    from pydantic_core import CoreSchema

UNIT_MICROSECONDS: dict[str, Decimal] = {
    "d": Decimal(86400000000),
    "h": Decimal(3600000000),
    "m": Decimal(60000000),
    "ms": Decimal(1000),
    "ns": Decimal("0.001"),
    "s": Decimal(1000000),
    "us": Decimal(1),
    "w": Decimal(604800000000),
    "µs": Decimal(1),
}

TERM_PATTERN = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(ns|us|µs|ms|s|m|h|d|w)")
_MIN_TIMEDELTA_US = Decimal(timedelta.min.days) * Decimal(86_400_000_000)
_MAX_TIMEDELTA_US = (
    Decimal(timedelta.max.days) * Decimal(86_400_000_000)
    + Decimal(timedelta.max.seconds) * Decimal(1_000_000)
    + Decimal(timedelta.max.microseconds)
)


class Duration(timedelta):
    """A ``timedelta`` that parses and formats human-readable duration strings."""

    def __str__(self) -> str:
        return format_duration(self)

    @classmethod
    def parse(cls, text: str) -> Duration:
        """Parse a human-readable duration string into a ``Duration``."""
        return parse_duration(text)

    @classmethod
    def from_timedelta(cls, value: timedelta) -> Duration:
        """Convert any ``timedelta`` to a ``Duration``."""
        if isinstance(value, cls):
            return value

        return cls(days=value.days, seconds=value.seconds, microseconds=value.microseconds)

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: Any,  # noqa: ANN401 - Pydantic core schema protocol
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        del source_type, handler
        from pydantic_core import core_schema

        def to_duration(value: object) -> object:
            if isinstance(value, cls):
                return value

            if isinstance(value, timedelta):
                return cls.from_timedelta(value)

            if isinstance(value, str):
                return parse_duration(value)

            return value

        def wrap_timedelta(value: timedelta) -> Duration:
            return cls.from_timedelta(value)

        inner = core_schema.no_info_after_validator_function(
            wrap_timedelta,
            core_schema.timedelta_schema(),
        )

        return core_schema.no_info_before_validator_function(
            to_duration,
            inner,
            json_schema_input_schema=core_schema.union_schema(
                [
                    core_schema.str_schema(),
                    core_schema.int_schema(),
                    core_schema.float_schema(),
                ]
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(
                format_duration,
                return_schema=core_schema.str_schema(),
            ),
        )


def parse_duration(text: str) -> Duration:
    """Parse a duration string into a ``Duration`` (a ``datetime.timedelta`` subclass)."""
    s = text.strip()
    if not s:
        raise ValueError("Duration string cannot be empty")

    is_neg, s = _extract_sign(s)
    total_us = _parse_terms(s, text)
    signed_us = -total_us if is_neg else total_us
    if signed_us < _MIN_TIMEDELTA_US or signed_us > _MAX_TIMEDELTA_US:
        raise ValueError(f"Duration out of range for timedelta: '{text}'")

    try:
        return Duration(microseconds=int(signed_us))
    except OverflowError:
        raise ValueError(f"Duration out of range for timedelta: '{text}'") from None


def format_duration(td: timedelta) -> str:
    """Format a timedelta into its canonical duration string."""
    total_us = td.days * 86_400_000_000 + td.seconds * 1_000_000 + td.microseconds
    if total_us == 0:
        return "0s"

    is_neg = total_us < 0
    rem = abs(total_us)

    units: list[tuple[str, int]] = [
        ("w", 604_800_000_000),
        ("d", 86_400_000_000),
        ("h", 3_600_000_000),
        ("m", 60_000_000),
        ("s", 1_000_000),
        ("ms", 1_000),
        ("us", 1),
    ]
    parts: list[str] = []
    for u_name, u_factor in units:
        count = rem // u_factor
        if count > 0:
            parts.append(f"{count}{u_name}")
            rem %= u_factor

    res = "".join(parts)

    return f"-{res}" if is_neg else res


def format_iso8601_duration(td: timedelta) -> str:
    """Format a plain ``timedelta`` using ISO 8601 duration notation (matching Pydantic)."""
    total_us = td.days * 86_400_000_000 + td.seconds * 1_000_000 + td.microseconds
    if total_us == 0:
        return "PT0S"

    sign = "-" if total_us < 0 else ""
    rem = abs(total_us)
    days, rem = divmod(rem, 86_400_000_000)
    hours, rem = divmod(rem, 3_600_000_000)
    minutes, rem = divmod(rem, 60_000_000)
    seconds, microseconds = divmod(rem, 1_000_000)

    date_part = f"{days}D" if days else ""
    time_parts: list[str] = []
    if hours:
        time_parts.append(f"{hours}H")

    if minutes:
        time_parts.append(f"{minutes}M")

    if seconds or microseconds:
        if microseconds:
            frac = f"{microseconds:06d}".rstrip("0")
            time_parts.append(f"{seconds}.{frac}S")
        else:
            time_parts.append(f"{seconds}S")

    time_part = f"T{''.join(time_parts)}" if time_parts else ""

    return f"{sign}P{date_part}{time_part}"


def _extract_sign(s: str) -> tuple[bool, str]:
    is_neg = False
    if s.startswith("-"):
        is_neg = True
        s = s[1:].lstrip()
    elif s.startswith("+"):
        s = s[1:].lstrip()

    if not s or s.startswith(("-", "+")):
        raise ValueError("Invalid duration format: duplicate sign or empty magnitude")

    return is_neg, s


def _parse_terms(s: str, original_text: str) -> Decimal:
    idx = 0
    total_us = Decimal(0)
    terms_count = 0

    while idx < len(s):
        while idx < len(s) and s[idx].isspace():
            idx += 1

        if idx >= len(s):
            break

        m = TERM_PATTERN.match(s, idx)
        if not m:
            raise ValueError(f"Invalid duration syntax at: {s[idx:]}")

        num_str, unit = m.groups()
        num = Decimal(num_str)
        factor = UNIT_MICROSECONDS[unit]
        total_us += num * factor
        terms_count += 1
        idx = m.end()

    if terms_count == 0:
        raise ValueError(f"Invalid duration syntax in '{original_text}'")

    if total_us != total_us.to_integral_value():
        raise ValueError(
            f"Unrepresentable sub-microsecond precision in duration: '{original_text}'"
        )

    return total_us


__all__ = ["Duration", "format_duration", "format_iso8601_duration", "parse_duration"]
