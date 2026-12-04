"""Settings: config.toml for every operational value, the env file it names for credentials.

config.toml (project folder) holds host/port, URLs, timeouts and names; relative paths in it
resolve against that folder. The env file holds the credentials and the SQL Server host (TEST_DB_*);
they're never printed.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]  # the project folder: config.toml, .env, logos/, out/


def path(value: str) -> Path:
    """A path from config.toml: a relative one resolves against the project folder."""
    return ROOT / value


def load_settings(file: Path = ROOT / "config.toml") -> dict:
    with open(file, "rb") as f:
        return tomllib.load(f)


SETTINGS = load_settings()

_REQUIRED = (
    "TEST_DB_SERVER",
    "TEST_DB_USER",
    "TEST_DB_PASSWORD",
    "WHEELS_NEXT_API_KEY",
    "WHEELS_NEXT_API_SECRET",
)


@dataclass(frozen=True)
class Config:
    """Credentials (and the SQL Server host), from the env file."""

    db_server: str  # the SQL Server holding the report procedures and the AI data
    db_user: str
    db_password: str
    wheels_api_key: str  # Wheels Next API key
    wheels_api_secret: str
    llama_api_key: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Config:
        env = os.environ if environ is None else environ
        missing = [k for k in _REQUIRED if not env.get(k)]
        if missing:
            raise ValueError(f"Missing settings: {', '.join(missing)}")
        return cls(
            db_server=env["TEST_DB_SERVER"],
            db_user=env["TEST_DB_USER"],
            db_password=env["TEST_DB_PASSWORD"],
            wheels_api_key=env["WHEELS_NEXT_API_KEY"],
            wheels_api_secret=env["WHEELS_NEXT_API_SECRET"],
            llama_api_key=env.get("LLAMA_API_KEY", ""),
        )


def load_config() -> Config:
    load_dotenv(path(SETTINGS["secrets"]["env_file"]))
    return Config.from_env()
