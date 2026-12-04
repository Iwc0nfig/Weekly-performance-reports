"""python -m weekly_reports --tenant ID [--to EMAIL] [--cc EMAIL] [--bcc EMAIL] [--env dev|prod] [--dry-run] [--users N] [--managers N] [--out DIR] [--defer ISO_UTC]"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import SETTINGS, load_config, path
from .service import run_tenant


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly_reports", description="Send the weekly performance reports for one tenant.")
    parser.add_argument("--tenant", type=int, required=True, help="tenant id (tenantdb Id, as in TenantDataTable)")
    parser.add_argument("--env", default="dev", choices=["dev", "prod"], help="dev = the aidev database (default), prod = aiprod")
    parser.add_argument(
        "--to", help="test redirect: send every email here (required for dev; without it, prod sends to each person's own address)"
    )
    parser.add_argument("--cc", help="copy every email to this address instead of the table's CC (with --to: instead of none)")
    parser.add_argument("--bcc", help="blind-copy every email to this address instead of the table's BCC (with --to: instead of none)")
    parser.add_argument(
        "--dry-run", action="store_true", help="render HTML only: no email, no record (the procedure still rebuilds the week's rows)"
    )
    parser.add_argument("--users", type=int, default=0, help="max user reports, 0 = all (default 0)")
    parser.add_argument(
        "--managers", type=int, default=0, help="max manager reports, managers of managers included; 0 = all (default 0)"
    )
    parser.add_argument(
        "--out", type=Path, default=path(SETTINGS["run"]["out_dir"]), help="folder for the CSV and HTML (default: config.toml [run] out_dir)"
    )
    parser.add_argument("--defer", type=datetime.fromisoformat, help="deliver at this UTC time, e.g. 2026-11-30T07:00")
    args = parser.parse_args(argv)

    defer = args.defer.replace(tzinfo=args.defer.tzinfo or timezone.utc) if args.defer else None
    outcomes = run_tenant(
        load_config(),
        args.tenant,
        env=args.env,
        email_to=args.to,
        users=args.users,
        managers=args.managers,
        dry_run=args.dry_run,
        defer=defer,
        out_dir=args.out,
        cc=args.cc,
        bcc=args.bcc,
    )

    for o in outcomes:
        print(f"{o.status:<9} {o.kind:<8} {o.employee_id:>6}  {o.name}  {o.detail}".rstrip())
    counts = {s: sum(o.status == s for o in outcomes) for s in ("sent", "rendered", "skipped", "failed")}
    print(", ".join(f"{n} {s}" for s, n in counts.items() if n) or "nothing to do")
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
