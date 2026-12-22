"""Validate the production endpoint before the collector opens a connection."""

import os

import psycopg
from psycopg.conninfo import conninfo_to_dict

from .store import (
    PRIVILEGED_ROLES,
    PRODUCTION_PROJECT,
    DatabaseTargetError,
    is_production_target,
    validate_expected_target,
)


def validate_production_url(url: str, expected: str | None) -> None:
    """Bind the direct hostname or Supabase pooler login to the approved project."""
    validate_expected_target(expected)
    params = conninfo_to_dict(url)
    if params.get("sslmode") != "verify-full":
        raise DatabaseTargetError("verify_full_required")
    host = params.get("host", "").lower().rstrip(".")
    user = params.get("user", "")
    if not is_production_target(host, user):
        raise DatabaseTargetError("production_project_mismatch")
    role = user.removesuffix(f".{PRODUCTION_PROJECT}")
    if not role or role in PRIVILEGED_ROLES:
        raise DatabaseTargetError("restricted_writer_role_required")
    if params.get("dbname") != "postgres" or params.get("hostaddr"):
        raise DatabaseTargetError("unexpected_production_connection_parameters")


def main() -> int:
    try:
        validate_production_url(
            os.environ.get("DATABASE_URL", ""),
            os.environ.get("LO_DISCOVERY_DATABASE_TARGET"),
        )
    except (ValueError, psycopg.Error) as error:
        # Invalid DSNs may include credentials. Only emit controlled error codes.
        reason = (
            str(error)
            if isinstance(error, DatabaseTargetError)
            else "invalid_connection"
        )
        print(f"Production target check failed ({reason}).")
        return 1
    print("Production project and restricted writer connection settings verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
