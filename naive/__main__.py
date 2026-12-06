"""Write a naive solution file.

    PYTHONPATH=src python3 -m naive STYLE [OUTPUT] [--worklist PATH]

STYLE is `milk_run` or `supermarket`. OUTPUT defaults to solutions/naive_STYLE.txt.
Score the result with `node vendor/ti-testbench/cli.mjs OUTPUT`.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from naive import milk_run, supermarket
from warehouse import load_worklist

STYLES = {"milk_run": milk_run.solve, "supermarket": supermarket.solve}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="naive", description="Write a naive solution file.")
    parser.add_argument("style", choices=sorted(STYLES))
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument("--worklist", type=Path, default=Path("worklists/BIG_ORDER.txt"))
    args = parser.parse_args(argv)
    output = args.output or Path("solutions") / f"naive_{args.style}.txt"

    driver = STYLES[args.style](load_worklist(args.worklist))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(driver.solution_text())
    print(f"{args.style}: {driver.t} timesteps, {driver.refills} refills -> {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
