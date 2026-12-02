"""PYTHONPATH=src python3 -m fleet.analysis.bound_busstop

Bound for the bus-stop idea: a refill trip costs only the walk to the end of the pallets' row,
three timesteps to dock, the journey to the bottom row and back, and three to undock. The pallets
stay in their slots (pickers' work in moving them to and from the stop is not charged), and they
are unavailable to pickers only while the refiller is away with them. Not a legal solution."""

import statistics
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from fleet.core import INF, WIDTH, Chain, NoPlan
from fleet.lanes import BOTTOM, CORRIDOR, Solver, Trip, Tuning
from warehouse import load_worklist

GHOST = {}  # robot -> (pallets, stop cell), once the pallets are "taken"
orig_run = Solver._run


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
    self.trips[robot] = None
    self.trip_count += 1
    del GHOST[robot]
    return True


def run(job):
    bound, seed = job
    GHOST.clear()
    if bound:
        Solver._run = run_trip
    s = Solver(load_worklist("worklists/BIG_ORDER.txt"), replace(Tuning(), seed=seed))
    try:
        s.solve(give_up_at=45000)
    except Exception as e:
        return (None, f"{type(e).__name__}: {e}"[:100])
    return (s.done_at, s.refills, s.trip_count, s.floated)


if __name__ == "__main__":
    seeds = [166, 1, 2, 3, 4, 5]
    for bound in (False, True):
        with ProcessPoolExecutor(3) as pool:
            r = list(pool.map(run, [(bound, s) for s in seeds]))
        ok = [x[0] for x in r if x[0]]
        print(
            "bus-stop bound" if bound else "as is         ",
            r,
            "mean",
            round(statistics.mean(ok)) if ok else None,
            flush=True,
        )
