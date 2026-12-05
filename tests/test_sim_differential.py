"""Differential tests: our simulator against the referee's own code (vendor/ti-testbench/original.mjs).

Hundreds of small, crowded warehouses are played timestep by timestep, with actions
proposed from the current state (mostly plausible, sometimes junk). After every proposal,
both simulators run the whole solution so far, and must agree:

1. Both accept: identical completion, score and final state.
2. The referee rejects: we reject at the same timestep, with the same referee error code.
3. Only we reject: our rule is strict-only (no referee code), at the newest timestep.
   These are the documented validator gaps (vendor/ti-testbench/README.md).

Floors on accepted, rejected, strict-only and pallet-dragging timesteps keep the comparison
from passing vacuously.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from warehouse.parser import parse_worklist
from warehouse.sim.actions import parse_solution
from warehouse.sim.rules import Rule
from warehouse.sim.simulate import SimResult, simulate
from warehouse.sim.world import World

REPO = Path(__file__).resolve().parents[1]
BATCH = REPO / "vendor/ti-testbench/batch.mjs"
REFEREE_ERROR = re.compile(r"^timestep (\d+): error ([A-Z]+):")
NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))


class Referee:
    """A long-lived Node process running the verbatim referee, one JSON line per request."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            ["node", str(BATCH)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
        )

    def run(self, worklist: str, solution: str) -> dict:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps({"worklist": worklist, "solution": solution}) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        assert "ok" in reply, f"the referee threw: {reply}"
        return reply["ok"]

    def close(self) -> None:
        assert self.proc.stdin
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


@pytest.fixture(scope="module")
def referee() -> Iterator[Referee]:
    if shutil.which("node") is None:
        pytest.skip("Node.js is needed to run the vendored referee")
    ref = Referee()
    yield ref
    ref.close()


def our_final(world: World) -> dict:
    """Our state, in the batch runner's shape."""
    return {
        "robots": [
            {
                "x": world.rx[r],
                "y": world.ry[r],
                "storage": [[sku, n] for sku, n in sorted(world.storage[r].items()) if n],
                "docked": world.docked[r],
            }
            for r in range(world.robot_count)
        ],
        "pallets": [
            {"x": world.px[p], "y": world.py[p], "docked": world.docked_to[p], "count": world.count[p]}
            for p in range(world.pallet_count)
        ],
        "fulfilled": world.fulfilled,
    }


def assert_consistent(world: World) -> None:
    """The facts World stores twice (see its module docstring) agree with each other."""
    robots = {world.cell(world.rx[r], world.ry[r]): r for r in range(world.robot_count)}
    pallets = {world.cell(world.px[p], world.py[p]): p for p in range(world.pallet_count)}
    cells = range(world.grid.width * world.grid.height)
    assert [robots.get(c, -1) for c in cells] == world.cell_robot
    assert [pallets.get(c, -1) for c in cells] == world.cell_pallet
    for p in range(world.pallet_count):
        owners = [r for r in range(world.robot_count) if p in world.docked[r]]
        assert owners == ([] if world.docked_to[p] is None else [world.docked_to[p]])
    assert sorted(o for queue in world.open_orders.values() for o in queue) == [
        o for o in range(world.order_count) if not world.fulfilled[o]
    ]


def random_worklist(rng: random.Random) -> str:
    """A small warehouse packed into a corner next to a zone row, so robots constantly interact."""
    near_top = rng.random() < 0.5
    robot_rows = range(0, 6) if near_top else range(34, 40)
    cells = [(x, y) for y in robot_rows for x in range(6)]
    rng.shuffle(cells)
    n_robots, n_skus, n_pallets = rng.randint(1, 4), rng.randint(1, 3), rng.randint(1, 8)
    robots = cells[:n_robots]
    # Pallets must start off the zone rows (our parser enforces it; the referee doesn't check).
    pallet_cells = [c for c in cells[n_robots:] if c[1] not in (0, 39)][:n_pallets]
    pallets = [
        (x, y, i % n_skus if i < n_skus else rng.randrange(n_skus)) for i, (x, y) in enumerate(pallet_cells)
    ]
    stocked = sorted({s for _, _, s in pallets})
    orders = [
        " ".join(str(rng.choice(stocked)) for _ in range(rng.randint(1, 3))) for _ in range(rng.randint(1, 3))
    ]
    lines = [str(n_robots), *(f"{x} {y}" for x, y in robots), str(n_skus)]
    lines += [str(rng.randint(1, 3)) for _ in range(n_skus)]
    lines += [str(len(pallets)), *(f"{x} {y} {s}" for x, y, s in pallets), str(len(orders)), *orders]
    return "\n".join(lines) + "\n"


def random_timestep(rng: random.Random, t: int, world: World) -> list[str]:
    """Mostly plausible actions read from the current state, so robots really dock, drag and refill."""
    lines = []
    for r in range(world.robot_count):
        if rng.random() < 0.2:
            continue
        x, y = world.rx[r], world.ry[r]
        adjacent = [(x + dx, y + dy) for dx, dy in NEIGHBORS]
        adjacent_pallets = [c for c in adjacent if world.pallet_at(*c) >= 0]
        own_pallets = [(world.px[p], world.py[p]) for p in world.docked[r]]
        kind = rng.choice(["move"] * 4 + ["pick"] * 2 + ["dock", "undock", "fulfill"])
        target = rng.choice(adjacent)
        if kind in ("pick", "dock") and adjacent_pallets:
            target = rng.choice(adjacent_pallets)
        if kind == "undock" and own_pallets:
            target = rng.choice(own_pallets)
        if rng.random() < 0.1:
            kind = rng.choice(["move", "pick", "dock", "undock", "fulfill"])
            target = (rng.randint(-2, 61), rng.randint(-2, 41))
        lines.append(f"{t} {r} {kind} {target[0]} {target[1]}")
    return lines


def ours(worklist: str, solution: str) -> SimResult:
    wl = parse_worklist(worklist)
    return simulate(wl, parse_solution(solution, len(wl.robots)))


def test_agrees_with_the_referee_on_random_warehouses(referee: Referee) -> None:
    rng = random.Random(3)
    tally = {"accepted": 0, "referee-rejected": 0, "strict-only": 0, "dragged": 0}
    strict_rules: set[Rule] = set()
    for scenario in range(300):
        worklist = random_worklist(rng)
        solution: list[str] = []
        world = ours(worklist, "").world
        for t in range(30):
            committed = False
            for _attempt in range(25):
                text = "\n".join([*solution, *random_timestep(rng, t, world)])
                mine, theirs = ours(worklist, text), referee.run(worklist, text)
                context = f"scenario {scenario}\n{worklist}---\n{text}"
                if theirs["error"]:
                    t_ref, code = REFEREE_ERROR.match(theirs["error"]).groups()
                    assert mine.violation, (
                        f"the referee rejected but we accepted:\n{theirs['error']}\n{context}"
                    )
                    assert (mine.violation.timestep, mine.violation.rule.referee) == (int(t_ref), code), (
                        context
                    )
                    tally["referee-rejected"] += 1
                elif mine.violation:
                    assert mine.violation.rule.referee is None, f"{mine.violation.render()}\n{context}"
                    assert mine.violation.timestep == t, context
                    tally["strict-only"] += 1
                    strict_rules.add(mine.violation.rule)
                else:
                    assert (mine.completed, mine.score) == (theirs["completed"], theirs["score"]), context
                    assert our_final(mine.world) == theirs["final"], context
                    assert_consistent(mine.world)
                    moved = any(
                        world.docked_to[p] is not None
                        and (world.px[p], world.py[p]) != (mine.world.px[p], mine.world.py[p])
                        for p in range(world.pallet_count)
                    )
                    tally["dragged"] += moved
                    tally["accepted"] += 1
                    solution = text.split("\n")
                    world = mine.world
                    committed = True
                    break
            if not committed or world.completed:
                break
    # Floors at about half of what seed 3 produces (6,247 / 22,536 / 842 / 24), so the
    # comparison can't silently go vacuous if the generator changes.
    assert tally["accepted"] > 3000, tally
    assert tally["referee-rejected"] > 10000, tally
    assert tally["dragged"] > 400, tally
    assert tally["strict-only"] > 10, tally
    # FULFILL_ORDER_TAKEN is too rare for random play; test_referee_accepts_what_we_reject covers it.
    assert strict_rules >= {Rule.SWAP, Rule.SHARED_LANDING}, strict_rules


# --- the documented gaps, explicitly -------------------------------------------------------------

# docs/notes/referee-loses-a-pallet/arrives-first, up to the move that loses robot 0's pallet:
# it enters (10, 5) on an earlier line than robot 1's pallet leaves it.
LOST_WORKLIST = "2\n8 5\n10 3\n1\n5\n2\n9 5 0\n10 4 0\n1\n0\n"
LOSE_A_PALLET = "0 0 dock 9 5\n0 1 dock 10 4\n1 1 move 10 4\n2 0 move 9 5\n2 1 move 11 4\n"

GAPS = [
    # (name, worklist, solution, our strict rule)
    (
        "head-on swap",
        "2\n10 20\n11 20\n1\n9\n1\n30 30 0\n1\n0\n",
        "0 0 move 11 20\n0 1 move 10 20",
        Rule.SWAP,
    ),
    (
        "two dragged pallets land in one cell",
        "2\n10 10\n13 11\n1\n100\n2\n11 10 0\n13 10 0\n1\n0\n",
        "0 0 dock 11 10\n0 1 dock 13 10\n1 0 move 11 10\n1 1 move 12 11",
        Rule.SHARED_LANDING,
    ),
    (
        "a robot lands where another robot's dragged pallet lands",
        "2\n10 10\n12 11\n1\n100\n1\n11 10 0\n1\n0\n",
        "0 0 dock 11 10\n1 0 move 11 10\n1 1 move 12 10",
        Rule.SHARED_LANDING,
    ),
    (
        "two robots fulfill the one remaining identical order",
        "2\n5 0\n7 0\n1\n100\n2\n5 1 0\n7 1 0\n2\n0\n0 0\n",
        "0 0 pick 5 1\n0 1 pick 7 1\n1 0 fulfill 0 0\n1 1 fulfill 0 0",
        Rule.FULFILL_ORDER_TAKEN,
    ),
    (
        "an undock aimed off the grid, which the referee reads as the robot's own pallet",
        "1\n10 20\n1\n100\n1\n11 20 0\n1\n0\n",
        "0 0 dock 11 20\n1 0 undock 111 19",
        Rule.UNDOCK_OFF_GRID,
    ),
    (
        "a robot drags a pallet onto one the referee has lost",
        LOST_WORKLIST,
        LOSE_A_PALLET + "3 1 move 10 4",
        Rule.ENTER_LOST_PALLET,
    ),
    (
        "a robot walks onto a pallet the referee has lost",
        LOST_WORKLIST,
        LOSE_A_PALLET + "3 1 undock 11 5\n4 1 move 10 4\n5 1 move 10 5",
        Rule.ENTER_LOST_PALLET,
    ),
]


@pytest.mark.parametrize(("name", "worklist", "solution", "rule"), GAPS, ids=[g[0] for g in GAPS])
def test_referee_accepts_what_we_reject(
    referee: Referee, name: str, worklist: str, solution: str, rule: Rule
) -> None:
    assert referee.run(worklist, solution)["error"] is None, f"the referee no longer accepts: {name}"
    assert ours(worklist, solution).violation.rule is rule


def test_with_swaps_allowed_we_agree_with_the_referee_on_a_robot_swap(referee: Referee) -> None:
    worklist, solution = GAPS[0][1:3]
    wl = parse_worklist(worklist)
    mine = simulate(wl, parse_solution(solution, len(wl.robots)), allow_swaps=True)
    assert mine.violation is None
    assert our_final(mine.world) == referee.run(worklist, solution)["final"]


def test_the_referee_silently_ignores_the_extra_fulfill(referee: Referee) -> None:
    """Why FULFILL_ORDER_TAKEN exists: robot 1's fulfill did nothing, and its storage wasn't cleared."""
    final = referee.run(*GAPS[3][1:3])["final"]
    assert final["fulfilled"] == [True, False]
    assert final["robots"][1]["storage"] == [[0, 1]]


def test_the_referee_undocks_the_pallet_an_off_grid_target_aliases_to(referee: Referee) -> None:
    """Why UNDOCK_OFF_GRID exists: `undock 111 19` really did undock the pallet at (11, 20)."""
    final = referee.run(*GAPS[4][1:3])["final"]
    assert final["pallets"][0]["docked"] is None
    assert final["robots"][0]["docked"] == []


NOTES = REPO / "docs/notes/referee-loses-a-pallet"


@pytest.mark.parametrize("case", ["arrives-first", "leaves-first"])
def test_we_lose_the_same_pallets_as_the_referee(referee: Referee, case: str) -> None:
    """The note's two solutions: the referee rejects arrives-first's undock (error U), not leaves-first's."""
    worklist = (NOTES / f"{case}_worklist.txt").read_text()
    solution = (NOTES / f"{case}_solution.txt").read_text()
    theirs, mine = referee.run(worklist, solution), ours(worklist, solution)
    if theirs["error"] is None:
        assert mine.violation is None
        assert our_final(mine.world) == theirs["final"]
    else:
        assert (str(mine.violation.timestep), mine.violation.rule.referee) == REFEREE_ERROR.match(
            theirs["error"]
        ).groups()


@pytest.mark.parametrize(
    "then",
    [
        "3 0 undock 10 5",  # error U: the pallet is there, but the referee can't find it
        "3 0 pick 10 5",  # error K
        "3 0 move 8 5\n4 0 undock 9 5",  # moving the pallet again makes the referee find it
    ],
    ids=["undock it", "pick from it", "move it again, then undock it"],
)
def test_a_lost_pallet_matches_the_referee(referee: Referee, then: str) -> None:
    solution = LOSE_A_PALLET + then
    theirs, mine = referee.run(LOST_WORKLIST, solution), ours(LOST_WORKLIST, solution)
    if theirs["error"] is None:
        assert mine.violation is None
        assert our_final(mine.world) == theirs["final"]
    else:
        assert (str(mine.violation.timestep), mine.violation.rule.referee) == REFEREE_ERROR.match(
            theirs["error"]
        ).groups()


def test_file_order_decides_which_pallet_is_lost(referee: Referee) -> None:
    """Swap the two move lines of timestep 2, keeping the robot IDs: now nothing is lost."""
    reordered = LOSE_A_PALLET.replace("2 0 move 9 5\n2 1 move 11 4", "2 1 move 11 4\n2 0 move 9 5")
    assert reordered != LOSE_A_PALLET
    for solution, lost in ((LOSE_A_PALLET, {0}), (reordered, set())):
        assert ours(LOST_WORKLIST, solution).world.lost == lost
        assert (referee.run(LOST_WORKLIST, solution + "3 0 undock 10 5")["error"] is None) == (not lost)


@pytest.mark.parametrize("pallet", ["30 30 0", "11 20 0"], ids=["no pallet there", "not docked to it"])
def test_off_grid_undocks_the_referee_rejects_get_the_same_code(referee: Referee, pallet: str) -> None:
    worklist, solution = f"1\n10 20\n1\n100\n1\n{pallet}\n1\n0\n", "0 0 undock 111 19"
    code = REFEREE_ERROR.match(referee.run(worklist, solution)["error"]).group(2)
    assert ours(worklist, solution).violation.rule.referee == code


def test_trains_are_accepted_by_both(referee: Referee) -> None:
    worklist = "3\n10 20\n11 20\n12 20\n1\n9\n1\n30 30 0\n1\n0\n"
    solution = "0 2 move 13 20\n0 1 move 12 20\n0 0 move 11 20"
    assert referee.run(worklist, solution)["error"] is None
    assert ours(worklist, solution).violation is None
