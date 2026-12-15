#!/usr/bin/env python3
"""Apply SQL migrations in supabase/migrations/ to the Postgres database configured in DATABASE_URL."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import quote, unquote

import psycopg

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"


def _load_dotenv_file(env_path: Path) -> None:
    """Populate os.environ from a .env file without overriding existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def normalize_database_url(database_url: str) -> str:
    """Percent-encode username/password in DATABASE_URL so special characters like '@' parse safely."""
    if "://" not in database_url:
        return database_url
    scheme, rest = database_url.split("://", 1)
    cut_indices = [idx for idx in (rest.find("/"), rest.find("?")) if idx != -1]
    cut = min(cut_indices) if cut_indices else len(rest)
    authority = rest[:cut]
    suffix = rest[cut:]
    if "@" not in authority:
        return database_url
    userinfo, hostport = authority.rsplit("@", 1)
    if ":" in userinfo:
        username, password = userinfo.split(":", 1)
        encoded_userinfo = f"{quote(unquote(username), safe='')}:{quote(unquote(password), safe='')}"
    else:
        encoded_userinfo = quote(unquote(userinfo), safe="")
    return f"{scheme}://{encoded_userinfo}@{hostport}{suffix}"


def apply_migrations() -> None:
    _load_dotenv_file(REPO_ROOT / ".env")
    raw_database_url = os.environ.get("DATABASE_URL")
    if not raw_database_url:
        print("Error: DATABASE_URL is not set in environment or .env.", file=sys.stderr)
        sys.exit(1)

    database_url = normalize_database_url(raw_database_url)
    migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not migration_files:
        print(f"No migration files found in {MIGRATIONS_DIR}.")
        return

    # prepare_threshold=None ensures compatibility with Supavisor transaction pooling.
    with psycopg.connect(database_url, autocommit=True, prepare_threshold=None) as conn:
        for migration_path in migration_files:
            print(f"Applying migration: {migration_path.name}")
            sql = migration_path.read_text(encoding="utf-8")
            conn.execute(sql)
            print(f"Applied migration: {migration_path.name}")

    print("All migrations applied successfully.")


if __name__ == "__main__":
    apply_migrations()
