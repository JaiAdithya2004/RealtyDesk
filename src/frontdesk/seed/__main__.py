"""python -m frontdesk.seed [--dry-run] [--target test]"""

import argparse
from datetime import UTC, datetime

from frontdesk.config import get_settings
from frontdesk.db.session import make_engine
from frontdesk.seed import load
from frontdesk.seed.data import build_dataset


def main() -> None:
    ap = argparse.ArgumentParser(description="Load synthetic demo data")
    ap.add_argument("--dry-run", action="store_true", help="build data, print counts, touch no DB")
    ap.add_argument(
        "--target",
        choices=["main", "test"],
        default="main",
        help="main = DATABASE_URL (Supabase); test = local throwaway DB",
    )
    args = ap.parse_args()

    ds = build_dataset(datetime.now(UTC))
    if args.dry_run:
        print({k: len(v) for k, v in vars(ds).items() if isinstance(v, list)})
        return

    s = get_settings()
    url = s.sqlalchemy_test_url if args.target == "test" else s.sqlalchemy_url
    if not url:
        raise SystemExit("DATABASE_URL is not set. Copy .env.example to .env first.")
    print(load.load(make_engine(url), ds))


if __name__ == "__main__":
    main()
