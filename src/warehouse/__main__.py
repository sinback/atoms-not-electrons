"""Command-line entry point: `python -m warehouse <command> ...`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from warehouse.errors import LocatedError, WorklistError
from warehouse.parser import load_worklist, summarize
from warehouse.sim.actions import parse_solution
from warehouse.sim.simulate import simulate

DEFAULT_WORKLIST = "worklists/BIG_ORDER.txt"


def cmd_parse(args: argparse.Namespace) -> int:
    try:
        wl = load_worklist(args.worklist)
    except WorklistError as exc:
        print(exc.render(), file=sys.stderr)
        return 1
    print(f"{args.worklist}: OK\n{summarize(wl)}")
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    """Score a solution with our (strict) simulator. Exit 0 only if every order is fulfilled."""
    try:
        wl = load_worklist(args.worklist)
        with open(args.solution, encoding="utf-8") as f:
            solution = parse_solution(f.read(), len(wl.robots), source=args.solution)
    except LocatedError as exc:
        print(exc.render(), file=sys.stderr)
        return 1
    result = simulate(wl, solution, allow_swaps=args.allow_swaps)
    world = result.world
    progress = f"{world.fulfilled_count}/{world.order_count} orders fulfilled"
    print(f"{args.solution}: {progress}, timestep {world.tick}")
    if result.violation:
        print(result.violation.render(), file=sys.stderr)
        return 1
    if not result.completed:
        print("incomplete: not every order is fulfilled", file=sys.stderr)
        return 1
    print(f"score: {result.score}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m warehouse")
    sub = ap.add_subparsers(dest="command", required=True)
    parse_cmd = sub.add_parser("parse", help="validate a worklist and print a summary")
    parse_cmd.add_argument("worklist", help="path to a worklist file")
    parse_cmd.set_defaults(func=cmd_parse)
    sim_cmd = sub.add_parser("simulate", help="score a solution with our strict simulator")
    sim_cmd.add_argument("solution", help="path to a solution file")
    sim_cmd.add_argument(
        "--worklist", default=DEFAULT_WORKLIST, help=f"worklist file (default: {DEFAULT_WORKLIST})"
    )
    sim_cmd.add_argument(
        "--allow-swaps",
        action="store_true",
        help="accept two robots trading cells head-on, as the official testbench does",
    )
    sim_cmd.set_defaults(func=cmd_simulate)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
