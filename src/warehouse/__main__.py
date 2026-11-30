"""Command-line entry point: `python -m warehouse <command> ...`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from warehouse.errors import WorklistError
from warehouse.parser import load_worklist, summarize


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m warehouse")
    sub = ap.add_subparsers(dest="command", required=True)
    parse_cmd = sub.add_parser("parse", help="validate a worklist and print a summary")
    parse_cmd.add_argument("worklist", help="path to a worklist file")
    args = ap.parse_args(argv)

    if args.command == "parse":
        try:
            wl = load_worklist(args.worklist)
        except WorklistError as exc:
            print(exc.render(), file=sys.stderr)
            return 1
        print(f"{args.worklist}: OK\n{summarize(wl)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
