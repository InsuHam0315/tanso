"""Initialize database: create DB+user if needed, run migrations, apply seeds.

Usage:
    python -m src.scripts.init_db
    python -m src.scripts.init_db --skip-create-db
    python -m src.scripts.init_db --reset

For Supabase, use --skip-create-db because the project already provides the
postgres database and postgres role.
"""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from src.core.config import get_settings

ROOT = Path(__file__).resolve().parents[3]
SEEDS_DIR = ROOT / "backend" / "seeds"
SEEDS_ORDER = [
    "01_emission_factors.sql",
    "02_speed_bin_factors.sql",
    "03_vehicles_sample.sql",
]


def psycopg_url(url: str) -> str:
    return url.replace("postgresql+psycopg", "postgresql").replace(
        "postgresql+asyncpg", "postgresql"
    )


def parse_db_url(url: str) -> dict[str, str]:
    parsed = urlparse(psycopg_url(url))
    return {
        "user": parsed.username or "elo",
        "password": parsed.password or "",
        "host": parsed.hostname or "localhost",
        "port": str(parsed.port or 5432),
        "dbname": (parsed.path or "/elo").lstrip("/"),
    }


def run_psql(
    *,
    superuser: str,
    super_password: str,
    host: str,
    port: str,
    db: str,
    sql: str | None = None,
) -> None:
    env = os.environ.copy()
    env["PGPASSWORD"] = super_password
    env["PGCLIENTENCODING"] = "UTF8"

    cmd = ["psql", "-U", superuser, "-h", host, "-p", port, "-d", db, "-v", "ON_ERROR_STOP=1"]
    if sql is not None:
        cmd.extend(["-c", sql])

    print(f"  > psql -U {superuser} -d {db}")
    result = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        raise RuntimeError(f"psql failed (exit {result.returncode})")
    if result.stdout.strip():
        print(result.stdout)


def apply_seed_file(database_url: str, file: Path) -> None:
    import psycopg

    print(f"  > seed {file.name}")
    with psycopg.connect(psycopg_url(database_url)) as conn:
        with conn.cursor() as cur:
            cur.execute(file.read_text(encoding="utf-8"))
        conn.commit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--superuser", default=os.environ.get("PGSUPERUSER", "postgres"))
    parser.add_argument("--skip-create-db", action="store_true")
    parser.add_argument("--skip-seeds", action="store_true")
    parser.add_argument("--reset", action="store_true", help="DROP and recreate database")
    args = parser.parse_args()

    settings = get_settings()
    db = parse_db_url(settings.database_url)
    print(f"Target: {db['user']}@{db['host']}:{db['port']}/{db['dbname']}")

    if not args.skip_create_db:
        super_pw = os.environ.get("PGPASSWORD") or getpass.getpass(
            f"Password for superuser '{args.superuser}': "
        )

        print("\n[1/3] Ensuring role + database exist")
        run_psql(
            superuser=args.superuser,
            super_password=super_pw,
            host=db["host"],
            port=db["port"],
            db="postgres",
            sql=(
                "DO $$ BEGIN "
                f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='{db['user']}') THEN "
                f"CREATE ROLE {db['user']} LOGIN PASSWORD '{db['password']}' CREATEDB; "
                "END IF; END $$;"
            ),
        )
        if args.reset:
            run_psql(
                superuser=args.superuser,
                super_password=super_pw,
                host=db["host"],
                port=db["port"],
                db="postgres",
                sql=f"DROP DATABASE IF EXISTS {db['dbname']};",
            )

        check = subprocess.run(
            [
                "psql",
                "-U",
                args.superuser,
                "-h",
                db["host"],
                "-p",
                db["port"],
                "-d",
                "postgres",
                "-tAc",
                f"SELECT 1 FROM pg_database WHERE datname='{db['dbname']}'",
            ],
            env={**os.environ, "PGPASSWORD": super_pw, "PGCLIENTENCODING": "UTF8"},
            capture_output=True,
            text=True,
        )
        if check.stdout.strip() != "1":
            run_psql(
                superuser=args.superuser,
                super_password=super_pw,
                host=db["host"],
                port=db["port"],
                db="postgres",
                sql=f"CREATE DATABASE {db['dbname']} OWNER {db['user']};",
            )
        run_psql(
            superuser=args.superuser,
            super_password=super_pw,
            host=db["host"],
            port=db["port"],
            db=db["dbname"],
            sql="CREATE EXTENSION IF NOT EXISTS postgis;",
        )

    print("\n[2/3] Running Alembic migrations")
    env = os.environ.copy()
    env["DATABASE_URL"] = settings.database_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=env,
        cwd=str(ROOT / "backend"),
        capture_output=True,
        text=True,
    )
    print(result.stdout)
    if result.returncode != 0:
        print(result.stderr, file=sys.stderr)
        return result.returncode

    if not args.skip_seeds:
        print("\n[3/3] Applying seed data")
        for fname in SEEDS_ORDER:
            seed_path = SEEDS_DIR / fname
            if seed_path.exists():
                apply_seed_file(settings.database_url, seed_path)
            else:
                print(f"  ! missing seed: {seed_path}")

    print("\nDatabase initialized successfully")
    return 0


if __name__ == "__main__":
    sys.exit(main())
