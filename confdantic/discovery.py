from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from confdantic.formats.base import Format
from confdantic.formats.registry import discovery_extensions, select_formats


def validate_app_name(app_name: str) -> str:
    if (
        not app_name
        or app_name in (".", "..")
        or "/" in app_name
        or "\\" in app_name
        or ".." in app_name
        or "\x00" in app_name
    ):
        raise ValueError(f"Invalid app_name: {app_name!r}")

    return app_name


def _home_dir() -> Path:
    if sys.platform != "win32" and os.environ.get("HOME") == "":
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)

    return Path.home()


def _first_regular_file(candidates: Iterable[Path]) -> Path | None:
    for candidate in candidates:
        if candidate.exists() or candidate.is_symlink():
            if not candidate.is_file():
                raise ValueError(
                    f"Discovered configuration path '{candidate}' is not a regular file"
                )

            return candidate

    return None


def user_root(app_name: str, environment: Mapping[str, str]) -> Path:
    validate_app_name(app_name)
    if os.name == "nt":
        raw = environment.get("APPDATA", "")
        base = Path(raw) if raw and Path(raw).is_absolute() else _home_dir() / "AppData" / "Roaming"
    else:
        raw = environment.get("XDG_CONFIG_HOME", "")
        base = Path(raw) if raw and Path(raw).is_absolute() else _home_dir() / ".config"

    return base / app_name


def discover_user_file(
    app_name: str, extensions: Sequence[str], environment: Mapping[str, str]
) -> Path | None:
    root = user_root(app_name, environment)
    return _first_regular_file(root / f"config{extension}" for extension in extensions)


def discover_system_file(
    app_name: str, extensions: Sequence[str], environment: Mapping[str, str]
) -> Path | None:
    validate_app_name(app_name)
    if os.name == "nt":
        raw = environment.get("ProgramData", "")
        base = Path(raw) if raw and Path(raw).is_absolute() else Path("C:\\ProgramData")
        roots = [base / app_name]
    else:
        raw_dirs = environment.get("XDG_CONFIG_DIRS") or "/etc/xdg"
        valid_dirs = [
            Path(part.strip())
            for part in raw_dirs.split(":")
            if part.strip() and Path(part.strip()).is_absolute()
        ]
        if not valid_dirs:
            valid_dirs = [Path("/etc/xdg")]

        roots = [directory / app_name for directory in valid_dirs]

    return _first_regular_file(
        root / f"config{extension}" for root in roots for extension in extensions
    )


def config_edit_path(
    path: str | Path | None = None,
    *,
    app_name: str | None = None,
    formats: Sequence[str | Format] = (),
) -> Path:
    if path is not None:
        if str(path) == "-":
            raise ValueError("standard input cannot be edited")

        return Path(path)

    if app_name is None or not formats:
        raise ValueError("app_name and formats are required without an explicit path")

    validate_app_name(app_name)
    selected = select_formats(formats)
    extensions = discovery_extensions(selected)
    environment = os.environ

    return (
        discover_user_file(app_name, extensions, environment)
        or user_root(app_name, environment) / f"config{extensions[0]}"
    )


__all__ = [
    "config_edit_path",
    "discover_system_file",
    "discover_user_file",
    "user_root",
    "validate_app_name",
]
