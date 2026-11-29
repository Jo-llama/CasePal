"""Issue a local dev staff token (never available when deployed).

uv run python -m casepal_api.devtoken --oid lawyer-1 --role HandlingLawyer
uv run python -m casepal_api.devtoken --oid dms-1 --role Export.Read --app   # DMS integration
"""

from __future__ import annotations

import argparse
import sys

from casepal_api.auth import DevAuthenticator, StaffRole
from casepal_api.settings import ApiSettings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--oid", required=True)
    parser.add_argument("--role", action="append", choices=[r.value for r in StaffRole], default=[])
    parser.add_argument("--app", action="store_true", help="app-only token (integration)")
    args = parser.parse_args()
    settings = ApiSettings()
    if settings.env.is_deployed:
        print("dev tokens are not available in deployed environments", file=sys.stderr)
        return 1
    key = settings.dev_auth_key.get_secret_value()
    if not key:
        print("set CASEPAL_DEV_AUTH_KEY in .env", file=sys.stderr)
        return 1
    roles = [StaffRole(r) for r in args.role]
    print(DevAuthenticator(bytes.fromhex(key)).issue(args.oid, roles, app=args.app))
    return 0


if __name__ == "__main__":
    sys.exit(main())
