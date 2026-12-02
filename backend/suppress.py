"""Add, list, and remove CASL suppressions.

Examples:
    python backend/suppress.py add --email prospect@example.com --reason "asked"
    python backend/suppress.py add --domain example.com
    python backend/suppress.py list
    python backend/suppress.py remove --email prospect@example.com
"""

import argparse
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "backend"))

from agents.suppression import (  # noqa: E402
    add_suppression,
    list_suppressions,
    remove_suppression,
)


def _one_target(email: str | None, domain: str | None) -> tuple[str, str] | None:
    if bool(email) == bool(domain):
        print("Provide exactly one of --email or --domain.", file=sys.stderr)
        return None
    if email:
        return "email", email
    return "domain", domain or ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage the CASL suppression list.")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="Suppress an email address or a whole domain.")
    add.add_argument("--email", help="Address that must not be emailed.")
    add.add_argument("--domain", help="Domain that must not be emailed, including subdomains.")
    add.add_argument("--reason", default="", help="Why this entry exists.")

    sub.add_parser("list", help="Print every suppression.")

    remove = sub.add_parser("remove", help="Remove one email or domain suppression.")
    remove.add_argument("--email")
    remove.add_argument("--domain")

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 2

    if args.command == "list":
        rows = list_suppressions()
        if not rows:
            print("No suppressions.")
            return 0
        for row in rows:
            print(
                f"{row['kind']}\t{row['value']}\t{row['source']}\t{row['reason']}\t{row['created_at']}"
            )
        return 0

    target = _one_target(args.email, args.domain)
    if target is None:
        return 2
    kind, value = target

    if args.command == "add":
        try:
            outcome = add_suppression(kind, value, reason=args.reason, source="cli")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if outcome == "exists":
            print(f"Already suppressed: {kind} {value.strip().casefold()}")
        else:
            print(f"Suppressed {kind} {value.strip().casefold()}.")
        return 0

    if args.command == "remove":
        try:
            removed = remove_suppression(kind, value)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if not removed:
            print(f"No suppression matched {kind} {value.strip().casefold()}.", file=sys.stderr)
            return 1
        print(f"Removed {kind} {value.strip().casefold()}.")
        return 0

    print(f"Unknown command {args.command}.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
