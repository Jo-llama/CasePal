"""Prepare the interview demo against the running local stack (never when deployed).

uv run python -m casepal_api.demo [--api URL] [--out .data/demo] [--today 2026-12-07]
uv run python -m casepal_api.demo --save-report     # keep the newest finished report

Writes the client's documents and the presenter's sheet, creates the case, the client and the
invitation through the staff API, and prints where everything is. Synthetic data only.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

import httpx

from casepal_api.auth import DevAuthenticator, StaffRole
from casepal_api.settings import ApiSettings

from .documents import generate
from .fallback import save_report
from .handout import handout
from .seed import seed
from .timeline import de, timeline

LAWYER_OID = "demo-lawyer"
TOKEN_HOURS = 6  # long enough for a rehearsal and the interview


class DemoError(Exception):
    pass


def _lawyer_token() -> str:
    settings = ApiSettings()
    if settings.env.is_deployed:
        raise DemoError("the demo is not available in deployed environments")
    key = settings.dev_auth_key.get_secret_value()
    if not key:
        raise DemoError("set CASEPAL_DEV_AUTH_KEY in .env")
    return DevAuthenticator(bytes.fromhex(key)).issue(
        LAWYER_OID, [StaffRole.HANDLING_LAWYER], ttl_seconds=TOKEN_HOURS * 3600
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m casepal_api.demo")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--out", type=Path, default=Path(".data/demo"))
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    parser.add_argument("--files-only", action="store_true", help="documents and sheet, no case")
    parser.add_argument("--save-report", action="store_true", help="keep the newest report")
    args = parser.parse_args()
    try:
        return _save(args) if args.save_report else _prepare(args)
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"the API did not answer ({type(exc).__name__}); is the stack up?", file=sys.stderr)
        return 1


def _save(args: argparse.Namespace) -> int:
    with httpx.Client(base_url=args.api, timeout=60) as client:
        headers = {"Authorization": f"Bearer {_lawyer_token()}"}
        saved = save_report(client, headers, args.out / "fallback")
    if not saved:
        raise DemoError("no finished report yet: run the story until the client confirms")
    for path in saved:
        print(f"Saved:      {path}")
    return 0


def _prepare(args: argparse.Namespace) -> int:
    t = timeline(args.today)
    documents = generate(t, args.out / "documents")
    sheet = args.out / "HANDOUT.md"
    sheet.write_text(handout(t), encoding="utf-8")
    print(f"Documents:  {documents[0].parent}  ({len(documents)} files)")
    print(f"Handout:    {sheet}")
    if args.files_only:
        return 0

    token = _lawyer_token()
    with httpx.Client(base_url=args.api, timeout=30) as client:
        reference = f"AR/{t.today:%Y}/D{t.today:%m%d}-{datetime.now():%H%M}"
        seeded = seed(client, {"Authorization": f"Bearer {token}"}, t, reference)
    token_file = args.out / "lawyer-token.txt"
    token_file.write_text(token + "\n", encoding="utf-8")
    token_file.chmod(0o600)

    print()
    print(f"Demo day:   {de(t.today)}  (Zugang {de(t.zugang)})")
    print(f"Case:       {seeded.reference}  ({seeded.case_id})")
    print(f"Client:     {seeded.link}")
    print("Lawyer:     http://localhost:3001/login  (paste the token below)")
    print(f"            {token_file}  (valid {TOKEN_HOURS} h)")
    print("Mail:       http://localhost:8025  (the client's one-time codes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
