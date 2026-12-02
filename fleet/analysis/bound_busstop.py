"""PYTHONPATH=src python3 -m fleet.analysis.bound_busstop [TOLL ...]

Bound for the bus-stop idea: a refill trip costs only the walk to the end of the pallets' row,
three timesteps to dock, the journey to the bottom row and back, and three to undock. The pallets
stay in their slots (pickers' work in moving them to and from the stop is not charged), and they
are unavailable to pickers only while the refiller is away with them. Not a legal solution."""

import statistics
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from fleet.core import INF, WIDTH, Chain, NoPlan
from fleet.lanes import BOTTOM, CORRIDOR, LANES, ROW_Y, Solver, Trip, Tuning
from warehouse import load_worklist

GHOST = {}  # robot -> (pallets, stop cell), once the pallets are "taken"
orig_run = Solver._run
# Timesteps a picker stands still for each pallet, when it goes to the stop and when it returns.
TOLL = [0]
# SKUs whose pallets live at the stop, so nobody carries them: they pay no toll.
RESIDENTS: set[int] = set()


def charge(solver, pallets, now):
    """Stand in for the carrying nobody has designed yet: the picker of the lane below each
    pallet's row loses TOLL timesteps, once its current plan is finished."""
    for p in pallets:
        if p in solver.wall_side or not TOLL[0] or solver.sku[p] in RESIDENTS:
            continue
        picker = min(ROW_Y.index(solver.slot[p][1]), len(LANES) - 1)
        busy_until = max(now, solver.fleet.free_at[picker], solver.sleep[picker])
        solver.sleep[picker] = busy_until + TOLL[0]


def run_trip(self, robot, now):
    f = self.fleet
    trip = self.trips[robot]
    if trip is None:
        first = self._most_urgent()
        if first is None:
            return orig_run(self, robot, now)
        pallets = [*self._companions(first), first]
        if first in self.wall_side:
            stops = [self._stand(first)]
        else:
            y = self.slot[first][1] + 1
            stops = [(CORRIDOR["L"] + 1, y), (CORRIDOR["R"] - 1, y)]
        chain = Chain(f, robot, now)
        try:
            chain.walk(stops, stay=3, limit=12000)
            chain.wait_until(max(self.last_pick[p] for p in pallets) + 1)
            taken_at = chain.t
            stop = chain.pos
            chain.wait(len(pallets))
            chain.walk([(x, BOTTOM) for x in range(WIDTH)], forever=True, limit=12000)
            chain.commit()
        except NoPlan:
            return False
        for p in pallets:
            self.gone_at[p] = taken_at
        charge(self, pallets, now)
        self.trips[robot] = Trip(
            collect=[], held=list(pallets), refilled=True, number=self._number_trip(), main=first
        )
        GHOST[robot] = (pallets, stop)
        return True
    if robot not in GHOST:
        return orig_run(self, robot, now)
    pallets, stop = GHOST[robot]
    chain = Chain(f, robot, now)
    try:
        chain.walk_to(stop, stay=len(pallets), limit=12000)
        chain.wait(len(pallets))
        back_at = chain.t
        chain.walk([(x, y) for x in range(WIDTH) for y in (16, 17)], forever=True, limit=12000)
        chain.commit()
    except NoPlan:
        return False
    for p in pallets:
        self.stock[p] = self.cap[p]
        self.ready_at[p] = back_at
        self.gone_at[p] = INF
        self.starved.discard(p)
        self.refills += 1
    charge(self, pallets, now)
    self.trips[robot] = None
    self.trip_count += 1
    del GHOST[robot]
    return True


def run(job):
    toll, seed = job  # toll None: the solver as it is
    GHOST.clear()
    if toll is not None:
        Solver._run = run_trip
        TOLL[0] = toll
    s = Solver(load_worklist("worklists/BIG_ORDER.txt"), replace(Tuning(), seed=seed))
    try:
        s.solve(give_up_at=45000)
    except Exception as e:
        return (None, f"{type(e).__name__}: {e}"[:100])
    return (s.done_at, s.refills, s.trip_count, s.floated)


if __name__ == "__main__":
    seeds = [166, 1, 2, 3, 4, 5]
    args = sys.argv[1:]
    if "--residents" in args:  # the two most-refilled SKUs of each kind of row live at the stop
        args.remove("--residents")
        RESIDENTS.update({0, 1, 4, 2})
    tolls = [int(a) for a in args] if RESIDENTS else [None, 0, *(int(a) for a in args)]
    for toll in tolls:
        with ProcessPoolExecutor(4) as pool:
            r = list(pool.map(run, [(toll, s) for s in seeds]))
        ok = [x[0] for x in r if x[0]]
        name = "as is" if toll is None else f"bus stop, toll {toll} per pallet each way"
        refills = round(statistics.mean(x[1] for x in r if x[0])) if ok else 0
        mean = round(statistics.mean(ok)) if ok else None
        print(f"{name:40s} mean {mean}  refills {refills}  failed {len(r) - len(ok)}  {ok}", flush=True)
