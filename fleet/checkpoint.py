"""Improve a finished run by going back to a checkpoint and changing one decision.

A tuning search changes a setting and runs everything again from timestep 0. That is a blunt
instrument: the setting changes thousands of decisions at once, and most of a new run is
spent redoing a beginning that was fine. This module does the opposite. It keeps one complete
run, saves the solver's whole state every so often while it runs, and then, over and over:

1. goes back to one of those checkpoints,
2. asks the solver to make one decision differently from there (a "nudge"),
3. runs only the rest, giving up as soon as it is slower than the best so far,
4. keeps the new ending if it finishes sooner.

In the literature this is large neighbourhood search ("destroy and repair", as in MAPF-LNS,
Li et al., IJCAI 2021), with "everything after timestep t" as the part destroyed and the
solver's own planning as the repair. The solver must be deterministic, so that a restored
checkpoint replays exactly.

Nothing here knows about any particular warehouse layout. A solver takes part by providing
the methods of `Checkpointable`, and a module-level function that builds one from a list of
nudges (see `fleet.improve` for the one that exists). The result is a list of
(timestep, nudge) pairs: building a solver with that list and running it reproduces the run.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

Nudge = tuple  # one decision made differently: whatever the solver's `apply` understands
Plan = list[tuple[int, Nudge]]  # nudges with the timestep each was made at, in time order


class Checkpointable(Protocol):
    """What a solver must offer. All of it is about one run in progress."""

    now: int  # the timestep the run has reached

    def advance(self, until: int | None = None, give_up_at: int = ...) -> bool:
        """Run on until `now` reaches `until` (None: to the end). False if stuck or too slow."""
        ...

    def finished(self) -> bool: ...

    def score(self) -> int:
        """Lower is better. Only meaningful once finished."""
        ...

    def snapshot(self) -> Any:
        """The whole state, to return to with `restore`. Must survive being restored many times."""
        ...

    def restore(self, snapshot: Any) -> None: ...

    def nudge(self, rng: random.Random) -> Nudge:
        """Choose one decision to make differently from now on, apply it, and return it."""
        ...

    def solution_text(self) -> str: ...


@dataclass
class Result:
    score: int
    plan: Plan  # every nudge in the best run, including those it started with
    solution: str
    trials: int = 0
    accepted: int = 0
    history: list[tuple[int, int, int]] = field(default_factory=list)  # (trial, timestep, new score)


def run_saving(solver: Checkpointable, every: int, give_up_at: int) -> list[tuple[int, Any]] | None:
    """Run to the end, saving a checkpoint each time the clock passes a multiple of `every`.

    None if the run got stuck or passed `give_up_at`.
    """
    saved = []
    while not solver.finished():
        if not solver.advance((solver.now // every + 1) * every, give_up_at):
            return None
        if not solver.finished():
            saved.append((solver.now, solver.snapshot()))
    return saved


def improve(
    solver: Checkpointable,
    plan: Plan,
    seconds: float,
    rng: random.Random,
    every: int = 500,
    not_before: int = 0,
    report: Callable[[str], None] | None = None,
) -> Result:
    """Improve the run that `solver` (fresh, built with `plan`) is about to make.

    `every`: timesteps between checkpoints. `not_before`: leave everything before this
    timestep alone (for example, a setup phase that is optimised separately).
    """
    deadline = time.time() + seconds
    saved = run_saving(solver, every, give_up_at=10**9)
    if saved is None:
        raise RuntimeError("the starting run did not finish")
    saved = [(t, snap) for t, snap in saved if t >= not_before]
    best = Result(solver.score(), list(plan), solution=solver.solution_text())
    # Nudges the solver was built with stay scheduled inside it, and so inside every snapshot:
    # going back to before one does not undo it. Nudges made here are made on the spot, so going
    # back to before one does undo it. The plan must keep the first kind and drop the second.
    made: Plan = []
    while time.time() < deadline and saved:
        # The later of two random checkpoints: late ones are cheaper to try, early ones can gain more.
        index = max(rng.randrange(len(saved)), rng.randrange(len(saved)))
        at, snap = saved[index]
        solver.restore(snap)
        if not solver.advance(at + rng.randrange(every), best.score):  # a moment between checkpoints
            continue
        if solver.finished():
            continue
        moment, nudge = solver.now, solver.nudge(rng)
        tail = run_saving(solver, every, give_up_at=best.score)
        best.trials += 1
        if tail is None or solver.score() >= best.score:
            continue
        best.score, best.solution = solver.score(), solver.solution_text()
        made = [*((t, n) for t, n in made if t < moment), (moment, nudge)]
        best.plan = sorted([*plan, *made], key=lambda entry: entry[0])  # stable: scheduled ones first
        best.accepted += 1
        best.history.append((best.trials, moment, best.score))
        saved = [*saved[: index + 1], *tail]
        if report:
            report(f"trial {best.trials}: {best.score} after {nudge} at timestep {moment}")
    return best


def _work(job: tuple) -> Result:
    make, plan, seconds, seed, every, not_before = job
    return improve(make(plan), plan, seconds, random.Random(seed), every, not_before)


def search(
    make: Callable[[Plan], Checkpointable],
    plan: Plan | None = None,
    minutes: float = 10,
    rounds: int = 1,
    workers: int = 4,
    seed: int = 0,
    every: int = 500,
    not_before: int = 0,
    report: Callable[[str], None] = print,
) -> Result:
    """Several independent searches at once, in rounds: each round starts from the best so far.

    `make` must be a module-level function (it is sent to worker processes) that builds a
    fresh solver which will apply the given nudges at their timesteps as it runs.
    """
    rng = random.Random(seed or time.time_ns())
    best: Result | None = None
    plan = list(plan or [])
    with ProcessPoolExecutor(workers) as pool:
        for round_number in range(1, rounds + 1):
            seconds = 60 * minutes / rounds
            jobs = [(make, plan, seconds, rng.randrange(10**9), every, not_before) for _ in range(workers)]
            results = list(pool.map(_work, jobs))
            winner = min(results, key=lambda r: r.score)
            trials = sum(r.trials for r in results)
            accepted = sum(r.accepted for r in results)
            ends = sorted(r.score for r in results)
            report(
                f"round {round_number}: best {winner.score} with {len(winner.plan)} nudges "
                f"({trials} tails tried, {accepted} kept; workers ended at {ends})"
            )
            if best is None or winner.score < best.score:
                best, plan = winner, winner.plan
    assert best is not None
    return best
