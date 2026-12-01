"""Write the multi-robot solution file.

    PYTHONPATH=src python3 -m fleet [OUTPUT] [--worklist PATH]

OUTPUT defaults to solutions/fleet_lanes.txt. Score it with `node vendor/ti-testbench/cli.mjs OUTPUT`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from fleet import lanes
from warehouse import load_worklist


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet", description="Write the multi-robot solution file.")
    parser.add_argument("output", nargs="?", type=Path, default=Path("solutions/fleet_lanes.txt"))
    parser.add_argument("--worklist", type=Path, default=Path("worklists/BIG_ORDER.txt"))
    parser.add_argument(
        "--tuning", default="{}", help="JSON overrides for lanes.Tuning, e.g. '{\"blocked\": 8}'"
    )
    args = parser.parse_args(argv)
    solver = lanes.solve(load_worklist(args.worklist), lanes.Tuning(**json.loads(args.tuning)))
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
