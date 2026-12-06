"""Differential tests: our simulator against the referee's own code (vendor/ti-testbench/original.mjs).

**Why this file matters.** Our score is decided by the referee (Tutor Intelligence's testbench),
not by us. A solver that's right by our simulator but wrong by theirs is worthless. So instead of
trusting our reading of the rules, we run the *same* worklist and solution through both and
compare their answers. That's what "differential" means: the tests never say what the right
answer is, only that the two programs agree. Read this file to see what "our simulator matches
the referee" actually promises, and where it deliberately doesn't.

**The two kinds of test here.**

- `test_agrees_with_the_referee_on_random_warehouses` is the big one. It plays hundreds of
  small, crowded, random warehouses timestep by timestep. Each new timestep's actions are
  proposed from the current state: mostly plausible moves, sometimes junk. After every proposal,
  both simulators run the whole solution so far, and their answers must fit one of three cases:

  1. Both accept: identical completion, score and final state.
  2. The referee rejects: we reject at the same timestep, with the same referee error code.
  3. Only we reject: our rule is strict-only (no referee code), at the newest timestep. These
     are the documented validator gaps (vendor/ti-testbench/README.md).

  Floors (minimum counts) on accepted, rejected, strict-only and pallet-dragging timesteps stop
  the test from passing vacuously, e.g. if a change made every random action get rejected.
- Everything below `# --- the documented gaps` is hand-written cases, one per known way we
  differ from the referee. Random play finds some of these rarely or never, so we pin each one.

**pytest in two minutes**, for the features this file uses:

- A function named `test_*` is a test; a failing `assert` fails it. The string after the comma
  in `assert x, message` is printed when the assert fails. Here that message is usually the
  worklist and solution, so you can replay a failure by hand.
- A *fixture* (`@pytest.fixture`) is setup a test asks for by naming it as a parameter: a test
  with a `referee` parameter gets the value the `referee` fixture yields. Code after `yield`
  is teardown, and runs once the tests are done with it. `scope="module"` means the fixture is
  built once for this whole file rather than once per test, because starting Node is slow.
- `@pytest.mark.parametrize` runs one test function several times, once per row of arguments.
  `ids=` names each run, so a failure reads `test_x[head-on swap]` instead of `test_x[0]`.
- `pytest.skip(...)` marks a test as skipped rather than failed (here, when Node isn't
  installed). Run `python3 -m pytest tests/test_sim_differential.py -v` to see every run by name.

**File formats**, briefly (PROJECT_INSTRUCTIONS.md has the full versions). A worklist is
count-prefixed lines: the number of robots, then one `x y` per robot; the number of SKUs, then
one pallet capacity per SKU; the number of pallets, then one `x y sku` per pallet; the number of
orders, then one line of SKUs per order. A solution is one action per line:
`timestep robot action x y`, e.g. `0 1 move 10 20` is "at timestep 0, robot 1 moves to (10, 20)".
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
    """A long-lived Node process running the verbatim referee, one JSON line per request.

    The referee is JavaScript, so we can't import it. Instead we start `batch.mjs` once and talk
    to it over pipes: write one JSON request line to its stdin, read one JSON reply line from
    its stdout. Starting Node per comparison would be far too slow for the tens of thousands of
    comparisons the random test makes.
    """

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            ["node", str(BATCH)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
        )

    def run(self, worklist: str, solution: str) -> dict:
        """The referee's verdict: a dict with `error` (None or text like "timestep 3: error B: ..."),
        `completed`, `score` and `final` (the end state; see batch.mjs for its shape).
        """
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps({"worklist": worklist, "solution": solution}) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        assert "ok" in reply, f"the referee threw: {reply}"
        return reply["ok"]

    def close(self) -> None:
        """Closing stdin tells batch.mjs there are no more requests, so it exits."""
        assert self.proc.stdin
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


@pytest.fixture(scope="module")
def referee() -> Iterator[Referee]:
    """One referee process shared by every test in this file, closed after the last one."""
    if shutil.which("node") is None:
        pytest.skip("Node.js is needed to run the vendored referee")
    ref = Referee()
    yield ref
    ref.close()


def our_final(world: World) -> dict:
    """Our end state, rebuilt in the same shape as the referee's `final`, so `==` can compare them.

    Our World stores state as parallel lists (`rx[r]` is robot r's x), while the referee stores
    objects. This translates ours into theirs. Storage drops SKUs with zero units, because the
    referee's storage map never holds them.
    """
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
    """The facts World stores twice (see its module docstring) agree with each other.

    For speed, World keeps some facts in two forms: where each robot is (`rx`, `ry`) and which
    robot is in each cell (`cell_robot`); the same for pallets; who's docked to whom, from both
    sides (`docked` and `docked_to`); and which orders are still open (`open_orders` and
    `fulfilled`). If an update changes one form and forgets the other, the referee comparison
    might not notice, but this check does.
    """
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
    """A small warehouse packed into a corner next to a zone row, so robots constantly interact.

    Everything starts in a 6x6 corner next to either the top row (fulfillment) or the bottom row
    (replenishment), with 1 to 4 robots, 1 to 3 SKUs, 1 to 8 pallets and 1 to 3 orders. Crowding
    is the point: most rule violations need two things in each other's way. Capacities are tiny
    (1 to 3), so pallets run out and need refilling. Orders only ask for SKUs some pallet holds.
    """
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
    """Mostly plausible actions read from the current state, so robots really dock, drag and refill.

    Purely random actions would almost all be rejected, and the test would never reach the
    interesting states (pallets being dragged, refilled, fulfilled). So for each robot: skip it
    20% of the time, otherwise pick an action kind (moves are most common) and aim it at a
    neighboring cell, preferring a cell that makes sense: a pallet to pick or dock, or its own
    pallet to undock. 10% of actions are replaced with junk aimed anywhere, even off the grid,
    to exercise the error paths.
    """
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
    """Our simulator's verdict on the same two texts the referee gets."""
    wl = parse_worklist(worklist)
    return simulate(wl, parse_solution(solution, len(wl.robots)))


def test_agrees_with_the_referee_on_random_warehouses(referee: Referee) -> None:
    """Grow 300 random solutions one timestep at a time, checking both simulators at every step.

    For each warehouse: up to 30 timesteps. For each timestep: up to 25 attempts at a random set
    of actions. Every attempt is judged by both simulators (the three cases in the module
    docstring). The first attempt that both accept is committed and becomes part of the solution,
    so the next timestep builds on a real, valid state. Rejected attempts are thrown away, but
    they've still been compared, which is where most of the error-code checking happens. A
    warehouse ends early if no attempt is accepted or every order is fulfilled.

    The seed is fixed (`random.Random(3)`), so every run plays exactly the same games, and a
    failure always reproduces. Each assert's message includes the scenario number, worklist and
    solution.
    """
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
#
# Each case below is one way we're deliberately stricter than the referee (README.md, "Known
# divergences from the referee"). Every case is checked from both sides: the referee must still
# accept it, so a referee update that closes a gap gets noticed, and we must reject it with our
# named rule.

# docs/notes/referee-loses-a-pallet/arrives-first, up to the move that loses robot 0's pallet:
# it enters (10, 5) on an earlier line than robot 1's pallet leaves it.
LOST_WORKLIST = "2\n8 5\n10 3\n1\n5\n2\n9 5 0\n10 4 0\n1\n0\n"
LOSE_A_PALLET = "0 0 dock 9 5\n0 1 dock 10 4\n1 1 move 10 4\n2 0 move 9 5\n2 1 move 11 4\n"

# One row per gap: (name, worklist, solution, our strict rule). Decoding the first worklist as an
# example: 2 robots at (10, 20) and (11, 20); 1 SKU with capacity 9; 1 pallet at (30, 30) holding
# SKU 0; 1 order for one unit of SKU 0. Its solution has both robots step into each other's cell
# at timestep 0: a head-on swap.
GAPS = [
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
    """Runs once per row of GAPS: the referee accepts the solution, and we reject it with `rule`."""
    assert referee.run(worklist, solution)["error"] is None, f"the referee no longer accepts: {name}"
    assert ours(worklist, solution).violation.rule is rule


def test_with_swaps_allowed_we_agree_with_the_referee_on_a_robot_swap(referee: Referee) -> None:
    """`allow_swaps=True` turns off our SWAP rule for robots; then we match the referee exactly.

    `GAPS[0][1:3]` takes the worklist and solution from the head-on swap row.
    """
    worklist, solution = GAPS[0][1:3]
    wl = parse_worklist(worklist)
    mine = simulate(wl, parse_solution(solution, len(wl.robots)), allow_swaps=True)
    assert mine.violation is None
    assert our_final(mine.world) == referee.run(worklist, solution)["final"]


def test_the_referee_silently_ignores_the_extra_fulfill(referee: Referee) -> None:
    """Why FULFILL_ORDER_TAKEN exists: robot 1's fulfill did nothing, and its storage wasn't cleared.

    Uses the "two robots fulfill the one remaining identical order" row of GAPS (index 3). The
    `*` unpacks the (worklist, solution) pair into `run`'s two arguments.
    """
    final = referee.run(*GAPS[3][1:3])["final"]
    assert final["fulfilled"] == [True, False]
    assert final["robots"][1]["storage"] == [[0, 1]]


def test_the_referee_undocks_the_pallet_an_off_grid_target_aliases_to(referee: Referee) -> None:
    """Why UNDOCK_OFF_GRID exists: `undock 111 19` really did undock the pallet at (11, 20).

    The referee looks pallets up by a single number per position, 100 * y + x. The grid is only
    60 wide, so an off-grid x can reach another row: (111, 19) and (11, 20) are both 2011. The
    row is GAPS index 4.
    """
    final = referee.run(*GAPS[4][1:3])["final"]
    assert final["pallets"][0]["docked"] is None
    assert final["robots"][0]["docked"] == []


# The referee can "lose" a dragged pallet: its position index forgets the pallet, so later
# actions can't find it. docs/notes/referee-loses-a-pallet.md explains how, with two example
# solutions. We copy that behavior so our error codes still match, and the tests below check it.
NOTES = REPO / "docs/notes/referee-loses-a-pallet"


@pytest.mark.parametrize("case", ["arrives-first", "leaves-first"])
def test_we_lose_the_same_pallets_as_the_referee(referee: Referee, case: str) -> None:
    """The note's two solutions: the referee rejects arrives-first's undock (error U), not leaves-first's.

    Whichever way the referee goes, we must go the same way: if it accepts, our end states
    match; if it rejects, we reject at the same timestep with the same code.
    """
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
    """After a pallet is lost, three follow-up actions on it get the referee's verdict exactly."""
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
    """Swap the two move lines of timestep 2, keeping the robot IDs: now nothing is lost.

    Within one timestep, the referee applies actions in file order, so line order matters even
    though the actions are meant to be simultaneous. `world.lost` is the set of pallets we
    track as lost; the referee's verdict on a later undock shows whether it lost the pallet too.
    """
    reordered = LOSE_A_PALLET.replace("2 0 move 9 5\n2 1 move 11 4", "2 1 move 11 4\n2 0 move 9 5")
    assert reordered != LOSE_A_PALLET
    for solution, lost in ((LOSE_A_PALLET, {0}), (reordered, set())):
        assert ours(LOST_WORKLIST, solution).world.lost == lost
        assert (referee.run(LOST_WORKLIST, solution + "3 0 undock 10 5")["error"] is None) == (not lost)


@pytest.mark.parametrize("pallet", ["30 30 0", "11 20 0"], ids=["no pallet there", "not docked to it"])
def test_off_grid_undocks_the_referee_rejects_get_the_same_code(referee: Referee, pallet: str) -> None:
    """An off-grid undock the referee *does* reject (nothing to alias to) gets its error code from us.

    The robot is never docked here, so with no pallet at the aliased cell, or one not docked to
    this robot, the referee rejects it. We must name the same code, not our strict UNDOCK_OFF_GRID.
    """
    worklist, solution = f"1\n10 20\n1\n100\n1\n{pallet}\n1\n0\n", "0 0 undock 111 19"
    code = REFEREE_ERROR.match(referee.run(worklist, solution)["error"]).group(2)
    assert ours(worklist, solution).violation.rule.referee == code


def test_trains_are_accepted_by_both(referee: Referee) -> None:
    """Three robots in a row all step right at once, each into a cell the one ahead is leaving.

    Not a swap and not a collision, so both simulators accept it, even though robot 0's line,
    which comes last in the file, moves into the cell robot 1 has only just left.
    """
    worklist = "3\n10 20\n11 20\n12 20\n1\n9\n1\n30 30 0\n1\n0\n"
    solution = "0 2 move 13 20\n0 1 move 12 20\n0 0 move 11 20"
    assert referee.run(worklist, solution)["error"] is None
    assert ours(worklist, solution).violation is None
