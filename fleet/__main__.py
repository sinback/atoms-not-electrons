"""Write the multi-robot solution file.

    PYTHONPATH=src python3 -m fleet [OUTPUT] [--worklist PATH]

OUTPUT defaults to a name in solutions/ that says what the run was: the lane widths, the
score, and whether robots were allowed to trade places.
Score it with `node vendor/ti-testbench/cli.mjs OUTPUT`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fleet import lanes
from warehouse import load_worklist


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet", description="Write the multi-robot solution file.")
    parser.add_argument(
        "output", nargs="?", type=Path, help="default: solutions/ plus a name that describes the run"
    )
    parser.add_argument("--worklist", type=Path, default=Path("worklists/BIG_ORDER.txt"))
    parser.add_argument(
        "--tuning", default="{}", help="JSON overrides for lanes.Tuning, e.g. '{\"blocked\": 8}'"
    )
    args = parser.parse_args(argv)
    tuning = lanes.Tuning(**json.loads(args.tuning))
    if pretend := lanes.pretend(tuning):
        print(
            f"error: {pretend} is experiment-only (lanes.EXPERIMENT_ONLY): such a run is not a legal "
            "solution, so no file is written. Score it with fleet.analysis.paired instead.",
            file=sys.stderr,
        )
        return 2
    solver = lanes.solve(load_worklist(args.worklist), tuning)
    if args.output is None:
        # e.g. lanes-2222_37106.txt, or lanes-1111_38294_swaps.txt if robots may trade places
        widths = "".join(map(str, lanes.WIDTHS))
        swaps = "_swaps" if solver.tuning.swaps else ""
        args.output = Path("solutions") / f"lanes-{widths}_{solver.done_at}{swaps}.txt"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(solver.fleet.solution_text())
    print(
        f"{solver.done_at} timesteps, {solver.refills} refills in {solver.trip_count} trips, "
        f"{solver.floated} orders picked by the runner, "
        f"{solver.fleet.searches} path searches -> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
