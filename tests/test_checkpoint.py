"""The checkpoint search (fleet/checkpoint.py), on a toy solver that has nothing to do with warehouses."""

from __future__ import annotations

import random

from fleet import checkpoint


class Walker:
    """Walks to 100. Each step takes 3 timesteps, or 1 once it has been told to hurry.

    It exists to implement `checkpoint.Checkpointable` with nothing else attached, so these
    tests exercise the search alone, independent of any real solver. A Protocol is satisfied
    by having its methods, not by inheriting from it, which is why the class line doesn't
    mention it: `now`, `advance`, `finished`, `score`, `snapshot`, `restore`, `nudge` and
    `solution_text` below are that contract. `apply` is the Walker's own: `advance` uses it to
    carry out the nudges scheduled in its plan, which is how `Walker(result.plan)` replays a run.
    """

    def __init__(self, plan: checkpoint.Plan) -> None:
        self.now, self.place, self.pace = 0, 0, 3
        self.log: list[int] = []  # the timestep of every step, as a stand-in for a solution
        self.schedule = list(plan)

    def finished(self) -> bool:
        return self.place >= 100

    def score(self) -> int:
        return self.now

    def advance(self, until: int | None = None, give_up_at: int = 10**9) -> bool:
        while not self.finished():
            while self.schedule and self.schedule[0][0] <= self.now:
                self.apply(self.schedule.pop(0)[1])
            if until is not None and self.now >= until:
                return True
            if self.now > give_up_at:
                return False
            self.log.append(self.now)
            self.place += 1
            self.now += self.pace
        return True

    def snapshot(self) -> tuple:
        return self.now, self.place, self.pace, tuple(self.log), tuple(self.schedule)

    def restore(self, snapshot: tuple) -> None:
        self.now, self.place, self.pace, log, schedule = snapshot
        self.log, self.schedule = list(log), list(schedule)

    def apply(self, nudge: checkpoint.Nudge) -> None:
        self.pace = nudge[1]

    def nudge(self, rng: random.Random) -> checkpoint.Nudge:
        choice = ("pace", rng.choice([1, 5]))  # hurry, or dawdle
        self.apply(choice)
        return choice

    def solution_text(self) -> str:
        return " ".join(map(str, self.log))


def test_the_search_keeps_only_changes_that_finish_sooner_and_its_plan_replays_exactly() -> None:
    plain = Walker([])
    plain.advance()
    assert plain.score() == 300

    result = checkpoint.improve(Walker([]), [], seconds=1.0, rng=random.Random(1), every=20)

    assert result.score < 300 and result.accepted >= 1 and result.trials >= result.accepted
    assert all(nudge == ("pace", 1) for _, nudge in result.plan)  # dawdling was never kept
    assert [t for t, _ in result.plan] == sorted(t for t, _ in result.plan)
    # The plan alone reproduces the run: same score, same solution.
    replay = Walker(result.plan)
    replay.advance()
    assert (replay.score(), replay.solution_text()) == (result.score, result.solution)


def test_nothing_before_not_before_is_touched() -> None:
    result = checkpoint.improve(Walker([]), [], seconds=0.5, rng=random.Random(2), every=20, not_before=150)

    assert result.plan and all(t >= 150 for t, _ in result.plan)


def test_nudges_the_solver_started_with_stay_in_the_plan() -> None:
    """They are scheduled inside the solver, so a change made before one does not undo it."""
    started_with = [(270, ("pace", 1))]  # hurry, but only near the end
    result = checkpoint.improve(
        Walker(started_with), started_with, seconds=1.0, rng=random.Random(3), every=20
    )

    assert result.accepted >= 1 and (270, ("pace", 1)) in result.plan
    replay = Walker(result.plan)
    replay.advance()
    assert (replay.score(), replay.solution_text()) == (result.score, result.solution)
