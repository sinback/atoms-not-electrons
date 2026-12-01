"""Actions and solution files.

A solution file has one action per line: `<timestep> <robot_id> <action> <x> <y>`
(PROJECT_INSTRUCTIONS.md, "Submission Format"). Parsing mirrors the official
testbench's checks (SB1-SB7, see vendor/ti-testbench/README.md), so anything we
accept, it accepts. It's stricter about integers, though: `12abc` is an error
here, not 12. Like the testbench, blank lines and `#` comment lines are allowed,
and error line numbers are the file's real ones.

Vocabulary: a `Solution` is the whole submission, every timestep's actions.
There's deliberately no type for a single timestep's actions beyond
`TickActions`, a plain tuple. "Plan" is reserved for what solvers do.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from warehouse import errors
from warehouse.model import Position

_TOKEN = re.compile(r"\S+")
_UINT = re.compile(r"[0-9]+")
_INT = re.compile(r"-?[0-9]+")


class ActionKind(StrEnum):
    MOVE = "move"
    PICK = "pick"
    DOCK = "dock"
    UNDOCK = "undock"
    FULFILL = "fulfill"


@dataclass(frozen=True, slots=True)
class Action:
    robot: int
    kind: ActionKind
    target: Position  # required by the file format, but a fulfill's target is ignored


# One timestep's actions, at most one per robot.
TickActions = tuple[Action, ...]


class InvalidSolution(ValueError):
    """A Solution built in code breaks its own rules: a solver bug, not a bad input file.

    Bad solution *files* raise a SolutionError (warehouse.errors) instead, with the line at fault.
    """


@dataclass(frozen=True)
class Solution:
    """Every timestep's actions. Timesteps where no robot acts are simply absent.

    Immutable all the way down: a read-only mapping of tuples of frozen actions.
    """

    steps: Mapping[int, TickActions]

    @classmethod
    def from_steps(cls, steps: Mapping[int, Iterable[Action]]) -> Solution:
        """Build a solution in code. Raises InvalidSolution on misuse (a solver bug, not bad input)."""
        frozen: dict[int, TickActions] = {}
        for t in sorted(steps):
            actions = tuple(steps[t])
            if t < 0:
                raise InvalidSolution(f"negative timestep {t}")
            robots = [a.robot for a in actions]
            if len(set(robots)) != len(robots):
                raise InvalidSolution(f"timestep {t} has more than one action for a robot: {robots}")
            if actions:
                frozen[t] = actions
        return cls(MappingProxyType(frozen))

    def actions_at(self, timestep: int) -> TickActions:
        return self.steps.get(timestep, ())

    @property
    def last_timestep(self) -> int:
        """The last timestep with an action, or -1 for an empty solution."""
        return max(self.steps, default=-1)


def format_solution(solution: Solution) -> str:
    """Serialize to the submission format, in timestep order."""
    lines = [
        f"{t} {a.robot} {a.kind} {a.target.x} {a.target.y}"
        for t in sorted(solution.steps)
        for a in solution.steps[t]
    ]
    return "".join(line + "\n" for line in lines)


def _error(
    cls: type[errors.SolutionError],
    message: str,
    source: str,
    line: int,
    text: str,
    token: int | None = None,
    *,
    label: str = "",
    note: str = "",
) -> errors.SolutionError:
    col, length = len(text) - len(text.lstrip()) + 1, len(text.strip())
    if token is not None:
        match = list(_TOKEN.finditer(text))[token]
        col, length = match.start() + 1, len(match.group())
    return cls(message, source=source, line=line, col=col, length=length, text=text, label=label, note=note)


def parse_solution(text: str, robot_count: int, *, source: str = "<string>") -> Solution:
    """Parse a solution file. Raises a SolutionError subclass on the first problem."""
    steps: dict[int, list[Action]] = {}
    previous = -1
    for line, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = stripped.split()
        if len(tokens) != 5:
            extra = 5 if len(tokens) > 5 else None
            raise _error(
                errors.ActionFormat,
                f"expected 5 fields (timestep robot action x y), found {len(tokens)}",
                source,
                line,
                raw,
                extra,
                label="unexpected extra field" if extra is not None else "",
            )
        timestep_tok, robot_tok, kind_tok, x_tok, y_tok = tokens
        for index, (tok, pattern, what) in enumerate(
            [(timestep_tok, _UINT, "timestep"), (robot_tok, _UINT, "robot ID")]
        ):
            if not pattern.fullmatch(tok):
                raise _error(
                    errors.ActionNotInteger,
                    f"expected a non-negative integer {what}, found {tok!r}",
                    source,
                    line,
                    raw,
                    index,
                    label="not a non-negative integer",
                )
        timestep, robot = int(timestep_tok), int(robot_tok)
        if timestep < previous:
            raise _error(
                errors.TimestepsOutOfOrder,
                f"timestep {timestep} comes after timestep {previous}",
                source,
                line,
                raw,
                0,
                label="out of order",
                note="actions must be listed in non-decreasing timestep order",
            )
        if robot >= robot_count:
            raise _error(
                errors.UnknownRobot,
                f"robot {robot} doesn't exist; the worklist has robots 0..{robot_count - 1}",
                source,
                line,
                raw,
                1,
                label="unknown robot",
            )
        if any(a.robot == robot for a in steps.get(timestep, ())):
            raise _error(
                errors.DuplicateRobotAction,
                f"robot {robot} already has an action at timestep {timestep}",
                source,
                line,
                raw,
                1,
                label="second action",
                note="each robot takes at most one action per timestep",
            )
        try:
            kind = ActionKind(kind_tok.lower())
        except ValueError:
            raise _error(
                errors.UnknownActionKind,
                f"unknown action {kind_tok!r}; expected one of {', '.join(k.value for k in ActionKind)}",
                source,
                line,
                raw,
                2,
                label="unknown action",
            ) from None
        for index, tok in ((3, x_tok), (4, y_tok)):
            if not _INT.fullmatch(tok):
                raise _error(
                    errors.ActionNotInteger,
                    f"expected an integer coordinate, found {tok!r}",
                    source,
                    line,
                    raw,
                    index,
                    label="not an integer",
                )
        steps.setdefault(timestep, []).append(Action(robot, kind, Position(int(x_tok), int(y_tok))))
        previous = timestep
    return Solution.from_steps(steps)
