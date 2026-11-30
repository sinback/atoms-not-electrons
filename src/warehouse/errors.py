"""Worklist errors that point at the exact line and token at fault.

Two families, matching the parser's two phases:

- WorklistSyntaxError: the text doesn't follow the file format (a missing line,
  a blank line inside the worklist, a non-integer, the wrong number of fields,
  leftover content).
- WorklistValidationError: the text is well-formed, but the warehouse it
  describes breaks the rules (no robots, off-grid positions, collisions,
  undefined SKUs, ...).

Every error renders like a compiler diagnostic:

    worklists/invalid/1.txt:2:1: error[out-of-bounds]: robot 0 starts at (1000, 1000), outside the 60x40 grid
       |
     2 | 1000 1000
       | ^^^^ x must be in 0..59
"""

from __future__ import annotations


class WorklistError(Exception):
    """Base class. `code` is a stable kebab-case id, handy for tests and grepping."""

    code = "worklist-error"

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
