"""How many times do robots follow each other, and do any trade cells head-on?

    PYTHONPATH=src python3 -m fleet.analysis.passes SOLUTION

It reads only the solution file and the worklist, so it works on any solver's output.
`SUBMISSIONS.md` records its head-on swap count for every uploaded file.
"""

from __future__ import annotations

import sys
from collections import defaultdict

from warehouse import load_worklist


def passes(solution_path: str, worklist_path: str = "worklists/BIG_ORDER.txt") -> tuple[int, int]:
    """Returns (follows, swaps) in a solution file.

    A follow is a robot stepping into the cell another robot leaves in the same timestep,
    going elsewhere: the rules allow it. A swap is two robots trading cells head-on: the
    referee accepts it, but it is one of its validator gaps. Pallets aren't considered.
    """
    wl = load_worklist(worklist_path)
    pos = {r.id: tuple(r.position) for r in wl.robots}
    moves: dict[int, dict[int, tuple[int, int]]] = defaultdict(dict)
    with open(solution_path, encoding="utf-8") as f:
        for line in f:
            t, r, kind, x, y = line.split()
            if kind == "move":
                moves[int(t)][int(r)] = (int(x), int(y))
    follows = swaps = 0
    for t in sorted(moves):
        leaving = {pos[r]: r for r in moves[t]}
        for r, to in moves[t].items():
            other = leaving.get(to)
            if other is not None and other != r:
                if moves[t][other] == pos[r]:
                    swaps += 1  # counted once from each side
                else:
                    follows += 1
        for r, to in moves[t].items():
            pos[r] = to
    return follows, swaps // 2


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__.split("\n\n")[1].strip(), file=sys.stderr)
        return 2
    follows, swaps = passes(args[0])
    print(f"robots following into a cell just left: {follows}; head-on swaps (a validator gap): {swaps}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
