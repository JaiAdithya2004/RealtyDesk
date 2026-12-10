"""python -m frontdesk.importer FILE.csv --tenant ID [--source S] [--apply] [--with-slots]

Default is a dry run: it validates and prints a report and writes nothing."""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from frontdesk.config import get_settings
from frontdesk.db.session import make_engine
from frontdesk.importer.inventory import apply_inventory, format_report, parse_inventory


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate and import a firm's inventory CSV")
    ap.add_argument("file", type=Path)
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--source", help="data_source for rows that do not set one")
    ap.add_argument("--apply", action="store_true", help="write to the database (default: dry run)")
    ap.add_argument("--with-slots", action="store_true", help="create visit slots for NEW projects")
    ap.add_argument("--target", choices=["main", "test"], default="main")
    args = ap.parse_args()

    now = datetime.now(UTC)
    parsed = parse_inventory(
        args.file.read_text(encoding="utf-8-sig"), today=now.date(), default_source=args.source
    )
    if parsed.errors or not args.apply:
        print(format_report(parsed))
        if parsed.errors:
            print("\nNothing was written: fix the errors above and re-run.")
            return 1
        print("\nDry run: nothing was written. Re-run with --apply to import.")
        return 0

    s = get_settings()
    url = s.sqlalchemy_test_url if args.target == "test" else s.sqlalchemy_url
    if not url:
        print("No database URL configured (.env).", file=sys.stderr)
        return 2
    engine = make_engine(url)
    with Session(engine) as db, db.begin():
        summary = apply_inventory(db, args.tenant, parsed, now, with_slots=args.with_slots)
    print(format_report(parsed, summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
