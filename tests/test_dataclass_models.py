from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import timedelta
from enum import Enum
from pathlib import Path
from typing import Literal

import jsonschema
import pytest

from confdantic import (
    ConfigError,
    ConfigValidationError,
    Contribution,
    Duration,
    Metadata,
    Secret,
    config_field,
    edit,
    env_vars,
    init,
    load,
    load_with_metadata,
    save,
    schema,
    set_key,
)


class LogLevel(Enum):
    DEBUG = "debug"
    INFO = "info"
    WARN = "warn"


def test_zero_optional_dependencies_in_isolated_subprocess(tmp_path: Path):
    config_toml = tmp_path / "config.toml"
    config_toml.write_text(
        'host = "0.0.0.0"\n'
        "port = 9000\n"
        'timeout = "2m30s"\n'
        'api_key = "top-secret-value"\n'
        "extra_typo = 1\n"
        "[db]\n"
        'url = "postgres://local/db"\n',
        encoding="utf-8",
    )
    config_json = tmp_path / "config.json"
    config_json.write_text(json.dumps({"port": 9001}), encoding="utf-8")

    script = f"""
import sys
for blocked in ("pydantic", "pydantic_core", "tomlkit", "ruamel", "ruamel.yaml", "jsonc", "filelock"):
    sys.modules[blocked] = None

from dataclasses import dataclass, field
from datetime import timedelta
import confdantic
from confdantic import (
    ConfigError,
    ConfigValidationError,
    Contribution,
    Duration,
    Secret,
    SourceKind,
    config_field,
    load_with_metadata,
)

for blocked in ("pydantic", "pydantic_core", "tomlkit", "ruamel", "ruamel.yaml", "jsonc", "filelock"):
    assert sys.modules[blocked] is None

@dataclass
class Database:
    url: str = "sqlite:///app.db"

@dataclass
class AppConfig:
    host: str = config_field(default="127.0.0.1", help="Bind host")
    port: int = config_field(default=8080, min=1, max=65535)
    timeout: Duration = Duration(seconds=30)
    api_key: Secret = config_field(default=Secret(""), env="API_KEY")
    db: Database = field(default_factory=Database)

    def validate_config(self, meta):
        if self.port == 13:
            raise ConfigError("unlucky port", key=("port",), origin=meta.where("port"))

cfg, meta = load_with_metadata(
    AppConfig,
    {str(config_toml)!r},
    formats=("toml",),
    env_prefix="MYAPP",
    environment={{"MYAPP_HOST": "10.0.0.1"}},
    contributions=[Contribution({{"port": 443}}, paths={{"port": "--port"}})],
)
assert cfg.host == "10.0.0.1"
assert cfg.port == 443
assert cfg.timeout == timedelta(seconds=150)
assert cfg.api_key.get_secret_value() == "top-secret-value"
assert str(cfg.api_key) == "[REDACTED]"
assert cfg.db.url == "postgres://local/db"
assert meta.where("api_key").raw_value == "[REDACTED]"
assert meta.where("port").source is SourceKind.FLAG
assert meta.where("host").source is SourceKind.ENV
assert len(meta.unknown_keys) == 1

cfg_json, _ = load_with_metadata(AppConfig, {str(config_json)!r}, formats=("json",), environment={{}})
assert cfg_json.port == 9001

cfg_no, _ = load_with_metadata(AppConfig, {str(config_toml)!r}, no_config=True, environment={{}})
assert cfg_no.port == 8080

try:
    load_with_metadata(AppConfig, no_config=True, environment={{}}, contributions=[Contribution({{"port": 13}})])
except ConfigValidationError as exc:
    assert "unlucky port" in str(exc)
else:
    raise AssertionError("expected ConfigValidationError")

print("OK")
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "OK"


def test_dataclass_nested_local_slots_init_false_aliases_and_constraints(tmp_path: Path):
    @dataclass(slots=True)
    class Nested:
        retries: int = config_field(default=3, min=0, max=10, key="retry-count")
        tag: str = config_field(default="prod", pattern=r"^[a-z]+$", min_length=2, max_length=8)
        computed: str = field(default="ignored", init=False)

    @dataclass(slots=True)
    class Config:
        mode: Literal["fast", "safe"] = "fast"
        level: LogLevel = LogLevel.INFO
        timeout: Duration = field(default_factory=lambda: Duration(seconds=30))
        plain_td: timedelta = timedelta(seconds=10)
        enabled: bool = False
        token: Secret = config_field(  # noqa: RUF009
            default_factory=lambda: Secret("init"), env="TOKEN"
        )
        nested: Nested = field(default_factory=Nested)
        tags: list[str] = field(default_factory=list)
        labels: dict[str, int] = field(default_factory=dict)

    path = tmp_path / "config.toml"
    path.write_text(
        'mode = "safe"\n'
        'level = "warn"\n'
        'timeout = "1h30m"\n'
        'plain_td = "PT45S"\n'
        'enabled = "y"\n'
        'token = "s3cr3t"\n'
        'tags = ["a", "b"]\n'
        "[nested]\n"
        "retry-count = 5\n"
        'tag = "dev"\n'
        "[labels]\n"
        "x = 1\n",
        encoding="utf-8",
    )
    cfg, meta = load_with_metadata(Config, path, formats=("toml",), environment={})
    assert cfg.mode == "safe"
    assert cfg.level is LogLevel.WARN
    assert cfg.timeout == timedelta(hours=1, minutes=30)
    assert cfg.plain_td == timedelta(seconds=45)
    assert cfg.enabled is True
    assert cfg.token.get_secret_value() == "s3cr3t"
    assert cfg.nested.retries == 5
    assert cfg.nested.tag == "dev"
    assert cfg.nested.computed == "ignored"
    assert cfg.tags == ["a", "b"]
    assert cfg.labels == {"x": 1}
    assert meta.where("token").raw_value == "[REDACTED]"

    # Bounds and pattern enforcement with exact provenance
    with pytest.raises(ConfigValidationError) as exc_info:
        load(
            Config,
            no_config=True,
            environment={},
            contributions=[
                Contribution({"nested.retry-count": 99, "nested.tag": "BAD!"}),
            ],
        )

    messages = str(exc_info.value)
    assert "nested.retry-count" in messages
    assert "nested.tag" in messages

    # Plain timedelta rejects human duration strings like "1w2d"
    with pytest.raises(ConfigValidationError):
        load(
            Config,
            no_config=True,
            environment={},
            contributions=[Contribution({"plain_td": "1w2d"})],
        )


def test_dataclass_persistence_editing_and_schema(tmp_path: Path):
    @dataclass
    class Server:
        host: str = config_field(default="127.0.0.1", help="Bind host")
        port: int = config_field(default=8080, min=1, max=65535, help="Bind port")

    @dataclass
    class Config:
        server: Server = field(default_factory=Server)
        timeout: Duration = timedelta(seconds=45)
        plain_td: timedelta = timedelta(minutes=5)
        secret_key: Secret = config_field(  # noqa: RUF009
            default_factory=lambda: Secret("never-written"), env=False
        )

    # env_vars respects env=False and nested fields
    names = [item.name for item in env_vars(Config, prefix="APP")]
    assert "APP_SERVER_HOST" in names
    assert "APP_SERVER_PORT" in names
    assert all("SECRET_KEY" not in name for name in names)

    # init omits secrets, writes comments, preserves Duration vs plain timedelta
    init_path = tmp_path / "config.toml"
    init(Config, init_path)
    init_text = init_path.read_text(encoding="utf-8")
    assert "never-written" not in init_text
    assert "secret_key" not in init_text
    assert 'timeout = "45s"' in init_text
    assert 'plain_td = "PT5M"' in init_text
    assert "# Bind port" in init_text

    # set_key and edit preserve comments
    set_key(init_path, "server.port", "9090", model=Config)
    assert load(Config, init_path, formats=("toml",), environment={}).server.port == 9090
    assert "# Bind port" in init_path.read_text(encoding="utf-8")

    with edit(init_path, Config) as editable:
        editable.server.host = "0.0.0.0"

    assert load(Config, init_path, formats=("toml",), environment={}).server.host == "0.0.0.0"
    assert "# Bind host" in init_path.read_text(encoding="utf-8")

    # save writes secrets and round-trips cleanly
    saved_path = tmp_path / "saved.toml"
    original = Config(
        server=Server(host="0.0.0.0", port=443),
        timeout=Duration(days=9),
        plain_td=timedelta(days=9),
        secret_key=Secret("real-secret"),
    )
    save(original, saved_path)
    saved_text = saved_path.read_text(encoding="utf-8")
    assert "1w2d" in saved_text
    assert "P9D" in saved_text
    assert "real-secret" in saved_text
    reloaded = load(Config, saved_path, formats=("toml",), environment={})
    assert reloaded == original

    # JSON Schema generation validates sparse documents and omits secret defaults
    generated = schema(Config, schema_id="https://example.com/config.json", title="App")
    assert generated["$id"] == "https://example.com/config.json"
    assert generated["title"] == "App"
    assert "default" not in generated["properties"]["secret_key"]
    jsonschema.validate(
        {"server": {"port": 9000}, "$schema": "https://example.com/config.json"}, generated
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"server": {"port": 99999}}, generated)


def test_dataclass_validate_config_hook():
    @dataclass
    class Config:
        tls: bool = False
        cert: str = ""

        def validate_config(self, meta: Metadata) -> None:
            if self.tls and not self.cert:
                raise ConfigError(
                    "cert required when tls is enabled", key=("cert",), origin=meta.where("tls")
                )

    with pytest.raises(ConfigValidationError, match="cert required when tls is enabled"):
        load(Config, no_config=True, environment={}, contributions=[Contribution({"tls": True})])
