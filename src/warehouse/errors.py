"""Errors that point at the exact line and token at fault, in worklists and solution files.

Every error derives from LocatedError. Worklist errors come in two families,
matching the parser's two phases:

- WorklistSyntaxError: the text doesn't follow the file format (a missing line,
  a blank line inside the worklist, a non-integer, the wrong number of fields,
  leftover content).
- WorklistValidationError: the text is well-formed, but the warehouse it
  describes breaks the rules (no robots, off-grid positions, collisions,
  undefined SKUs, ...).

Solution-file errors (SolutionError) cover the submission format. Each mirrors one of the
referee's SB1-SB7 checks; vendor/ti-testbench/README.md, "The referee's error codes", lists
them with our matching class.

Every error renders like a compiler diagnostic:

    worklists/invalid/1.txt:2:1: error[out-of-bounds]: robot 0 starts at (1000, 1000), outside the 60x40 grid
       |
     2 | 1000 1000
       | ^^^^ x must be in 0..59
"""

from __future__ import annotations


class LocatedError(Exception):
    """An error at a line and column of some input file, rendered like a compiler diagnostic.

    `code` is a stable kebab-case id, handy for tests and grepping.
    """

    code = "located-error"

    def __init__(
        self,
        message: str,
        *,
        source: str,
        line: int,
        col: int = 1,
        length: int = 0,
        text: str | None = None,
        label: str = "",
        note: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.source = source
        self.line = line  # 1-based
        self.col = col  # 1-based
        self.length = length  # characters to underline; 0 = point at col
        self.text = text  # the offending source line, if there is one
        self.label = label  # short text printed after the carets
        self.note = note  # extra context printed below the snippet

    def __str__(self) -> str:
        return self.render()

    def render(self) -> str:
        out = [f"{self.source}:{self.line}:{self.col}: error[{self.code}]: {self.message}"]
        if self.text is not None:
            gutter = " " * len(str(self.line))
            carets = "^" * max(self.length, 1)
            underline = f"{' ' * (self.col - 1)}{carets} {self.label}".rstrip()
            out += [f"{gutter} |", f"{self.line} | {self.text}", f"{gutter} | {underline}"]
        if self.note:
            out.append(f"note: {self.note}")
        return "\n".join(out)


class WorklistError(LocatedError):
    """Base class for problems in a worklist file."""

    code = "worklist-error"


# --- syntax ----------------------------------------------------------------------------------


class WorklistSyntaxError(WorklistError):
    code = "syntax"


class UnexpectedEndOfFile(WorklistSyntaxError):
    code = "unexpected-eof"


class InvalidInteger(WorklistSyntaxError):
    code = "invalid-integer"


class WrongFieldCount(WorklistSyntaxError):
    code = "wrong-field-count"


class BlankLine(WorklistSyntaxError):
    """A blank line between the first and last lines of the worklist.

    Blank lines before the first line and after the last one are fine. Inside the
    worklist, a blank line is ambiguous: it may be a line deleted by accident.
    """

    code = "blank-line"


class UnexpectedContent(WorklistSyntaxError):
    code = "unexpected-content"


# --- validation ------------------------------------------------------------------------------


class WorklistValidationError(WorklistError):
    code = "invalid"


class NoRobots(WorklistValidationError):
    code = "no-robots"


class NonPositiveCapacity(WorklistValidationError):
    code = "non-positive-capacity"


class OutOfBounds(WorklistValidationError):
    code = "out-of-bounds"


class PalletInZone(WorklistValidationError):
    code = "pallet-in-zone"


class Collision(WorklistValidationError):
    code = "collision"


class UnknownSku(WorklistValidationError):
    code = "unknown-sku"


class NoPalletForSku(WorklistValidationError):
    code = "no-pallet-for-sku"


# --- solution files --------------------------------------------------------------------------
# Mirrors the referee's SB1-SB7 checks, but strictly: no lenient integer parsing.


class SolutionError(LocatedError):
    """Base class for problems in a solution file (the `<timestep> <robot> <action> <x> <y>` format)."""

    code = "solution-error"


class ActionFormat(SolutionError):
    """A line without exactly five fields (referee SB1)."""

    code = "action-format"


class ActionNotInteger(SolutionError):
    """A timestep, robot ID or coordinate that isn't an integer (referee SB2, SB4, SB7)."""

    code = "action-not-integer"


class TimestepsOutOfOrder(SolutionError):
    """A timestep smaller than the one before it (referee SB3)."""

    code = "timesteps-out-of-order"


class UnknownRobot(SolutionError):
    """A robot ID the worklist doesn't define (referee SB4)."""

    code = "unknown-robot"


class DuplicateRobotAction(SolutionError):
    """Two actions for one robot in one timestep (referee SB5)."""

    code = "duplicate-robot-action"


class UnknownActionKind(SolutionError):
    """An action other than move, pick, dock, undock or fulfill (referee SB6)."""

    code = "unknown-action-kind"
