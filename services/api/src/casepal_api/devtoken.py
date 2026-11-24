"""Issue a local dev staff token (never available when deployed).

uv run python -m casepal_api.devtoken --oid lawyer-1 --role HandlingLawyer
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
    args = parser.parse_args()
    settings = ApiSettings()
    if settings.env.is_deployed:
        print("dev tokens are not available in deployed environments", file=sys.stderr)
        return 1
    key = settings.dev_auth_key.get_secret_value()
    if not key:
        print("set CASEPAL_DEV_AUTH_KEY in .env", file=sys.stderr)
        return 1
    print(DevAuthenticator(bytes.fromhex(key)).issue(args.oid, [StaffRole(r) for r in args.role]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
