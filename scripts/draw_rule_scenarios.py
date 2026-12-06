"""Draw every scenario in tests/test_sim_rules.py as pictures, for reviewers.

Writes docs/rules/README.md and one SVG per scenario in docs/rules/img/. Each SVG shows one
frame per timestep: the state at the start of the timestep, with its actions drawn on it.
The frames come from running the scenario through our own simulator, so they show what the
code under test did. Under each picture is also the referee's own verdict on the same files,
from the verbatim engine through vendor/ti-testbench/batch.mjs, so each card says whether the
referee agrees, or that the scenario is one of our stricter rules. Needs Node 20+.

Rerun it whenever tests/test_sim_rules.py changes. The output is deterministic, so an
unchanged test file gives an unchanged diff. Not run in CI.

    PYTHONPATH=src python3 scripts/draw_rule_scenarios.py
"""

from __future__ import annotations

import ast
import contextlib
import html
import importlib.util
import json
import re
import shutil
import subprocess
import textwrap
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from warehouse.parser import parse_worklist
from warehouse.sim.actions import Action, ActionKind, parse_solution
from warehouse.sim.rules import Violation, check_timestep
from warehouse.sim.systems import step
from warehouse.sim.world import World

REPO = Path(__file__).resolve().parents[1]
BATCH = REPO / "vendor" / "ti-testbench" / "batch.mjs"
TESTS = REPO / "tests" / "test_sim_rules.py"
OUT = REPO / "docs" / "rules"

CELL = 38  # px per grid cell
AXIS_LEFT, AXIS_TOP = 24, 18  # room for the axis numbers
CAPTION_LINE = 16  # px per caption line
MONO_CHAR = 7.3  # px per character of 12px monospace, to size captions
MAX_ROW = 980  # px: frames wrap onto a new row past this width
GAP = 14

# Hardcoded colors (an SVG shown through <img> can't read the page's theme), on an opaque
# background so the pictures read on GitHub's light and dark themes alike.
INK, MUTE, RULE, PANEL = "#141210", "#5d5750", "#cfcac2", "#ffffff"
CELL_FILL, GRID, OFF_GRID = "#fbfaf8", "#dcd7cf", "#e2ddd5"
FULFILL_ROW, REFILL_ROW = "#e3eefc", "#e6f4ea"
PALLET, BRICK, GREEN = "#d9b26a", "#c8371e", "#1f6b45"
SANS = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

GROUPS = (
    ("# --- what's allowed", "What's allowed"),
    ("# --- phase-order", "Phase-order semantics"),
)


@dataclass
class Scenario:
    group: str
    title: str
    test: str  # pytest id
    note: str
    robots: list[tuple[int, int]] | None = None  # None: the test builds its scenario in code
    pallets: list[tuple[int, int, int]] = field(default_factory=list)
    solution: str = ""
    orders: tuple[str, ...] = ("0",)
    capacity: int = 100
    expects: str = ""
    asserts: list[str] = field(default_factory=list)


@dataclass
class Frame:
    t: int
    robots: list[tuple[int, int, int, list[int]]]  # x, y, units held, docked pallet ids
    pallets: list[tuple[int, int, int, bool]]  # x, y, stock, docked?
    actions: tuple[Action, ...] = ()
    violation: Violation | None = None
    idle_before: tuple[int, int] | None = None  # (first, last) idle timesteps just before
    end: bool = False
    score: str | None = None  # drawn under an end state, for SCORED tests only


@dataclass
class Outcome:
    text: str  # one line, for the page
    violation: Violation | None = None
    completed: bool = False
    score: int = -1


# ------------------------------------------------------------------------------- reading tests


def load_tests() -> tuple[ModuleType, str]:
    spec = importlib.util.spec_from_file_location("test_sim_rules", TESTS)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, TESTS.read_text()


def comments_above(lines: list[str], lineno: int) -> str:
    notes, j = [], lineno - 2
    while j >= 0 and lines[j].strip().startswith("#"):
        notes.insert(0, lines[j].strip().lstrip("# "))
        j -= 1
    return " ".join(notes)


def case_ids(names: list[str]) -> list[str]:
    """pytest's ids for test_rule: a repeated name gets an index suffix."""
    repeated = {n for n, k in Counter(names).items() if k > 1}
    seen: Counter[str] = Counter()
    ids = []
    for n in names:
        ids.append(f"{n}{seen[n]}" if n in repeated else n)
        seen[n] += 1
    return ids


def scenarios(module: ModuleType, src: str) -> list[Scenario]:
    tree = ast.parse(src)
    lines = src.splitlines()
    cases = next(
        n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "CASES"
    )
    out = []
    ids = case_ids([c[0].name for c in module.CASES])
    for elt, (rule, robots, pallets, solution, orders), cid in zip(
        cases.value.elts, module.CASES, ids, strict=True
    ):
        out.append(
            Scenario(
                "One scenario per rule",
                rule.name,
                f"test_rule[{cid}]",
                comments_above(lines, elt.lineno),
                list(robots),
                list(pallets),
                solution,
                tuple(orders),
                expects=f"rejected with {rule.name}",
            )
        )
    markers = [(src[: src.index(m)].count("\n") + 1, name) for m, name in GROUPS]
    for node in tree.body:
        if (
            not (isinstance(node, ast.FunctionDef) and node.name.startswith("test_"))
            or node.name == "test_rule"
        ):
            continue
        group = "More rules"
        for line, name in markers:
            if line < node.lineno:
                group = name
        out += function_scenarios(module, src, node, group)
    return out


def function_scenarios(module: ModuleType, src: str, fn: ast.FunctionDef, group: str) -> list[Scenario]:
    """One scenario per `run(...)` call in a test function, its arguments evaluated as written."""
    doc = ast.get_docstring(fn) or ""
    asserts = [
        textwrap.dedent(ast.get_source_segment(src, s, padded=True) or "")
        for s in fn.body
        if isinstance(s, ast.Assert)
    ]
    calls = sorted(
        (n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "run"),
        key=lambda c: (c.lineno, c.col_offset),
    )
    if not calls:
        return [Scenario(group, fn.name, fn.name, doc, asserts=asserts)]
    # Evaluate the test's own local setup (like `robots = [...]`), skipping lines that read results.
    names = dict(vars(module))
    for stmt in fn.body:
        if isinstance(stmt, ast.Assign) and stmt not in calls:
            with contextlib.suppress(NameError):  # skips lines that read results, like `world = result.world`
                exec(compile(ast.Module([stmt], []), str(TESTS), "exec"), names)
    out = []
    params = ("robots", "pallets", "solution", "orders", "capacity")
    for k, call in enumerate(calls):
        args = dict(
            zip(params, (eval(ast.get_source_segment(src, a) or "", names) for a in call.args), strict=False)
        )
        args |= {
            kw.arg: eval(ast.get_source_segment(src, kw.value) or "", names) for kw in call.keywords if kw.arg
        }
        title = fn.name + (f" (run {k + 1} of {len(calls)})" if len(calls) > 1 else "")
        out.append(
            Scenario(
                group,
                title,
                fn.name,
                doc,
                list(args["robots"]),
                list(args["pallets"]),
                args["solution"],
                tuple(args.get("orders", ("0",))),
                args.get("capacity", 100),
                asserts=asserts,
            )
        )
    return out


# ------------------------------------------------------------------------------- simulating


def snapshot(world: World, t: int, **kw: Any) -> Frame:
    robots = [
        (world.rx[r], world.ry[r], sum(world.storage[r].values()), list(world.docked[r]))
        for r in range(world.robot_count)
    ]
    pallets = [
        (world.px[p], world.py[p], world.count[p], world.docked_to[p] is not None)
        for p in range(world.pallet_count)
    ]
    return Frame(t, robots, pallets, **kw)


# Tests whose subject is the score, so their end states show it. The other pictures leave it out:
# it isn't what they test, and adding it would redraw every one of them.
SCORED = {"test_zero_orders_scores_zero_only_for_an_empty_solution"}


def play(module: ModuleType, sc: Scenario) -> tuple[list[Frame], Outcome]:
    """The frames up to the first violation or completion, and how the run ended."""
    assert sc.robots is not None
    wl = parse_worklist(worklist_of(module, sc))
    solution = parse_solution(sc.solution, len(wl.robots))
    world = World.from_worklist(wl)
    if world.completed and not solution.steps:
        end = [snapshot(world, 0, end=True, score="score 0")] if sc.test in SCORED else []
        return end, Outcome("complete: no orders and an empty solution, so it scores 0", None, True, 0)
    frames: list[Frame] = []
    idle: list[int] = []
    for t in range(solution.last_timestep + 1):
        actions = solution.actions_at(t)
        if not actions:
            idle.append(t)
            step(world, actions)
            continue
        violation = check_timestep(world, actions)
        idle_span = (idle[0], idle[-1]) if idle else None
        frames.append(snapshot(world, t, actions=actions, violation=violation, idle_before=idle_span))
        idle = []
        result = step(world, actions)
        if violation:
            code = f"testbench error {violation.rule.referee}" if violation.rule.referee else "strict rule"
            text = f"rejected: {violation.rule.name} at timestep {t} ({code}): {violation.message}"
            return frames, Outcome(text, violation)
        if result.fulfilled and world.completed:
            frames.append(snapshot(world, t + 1, end=True, score=scored(sc, f"score {t + 1}")))
            later = [u for u in range(t + 1, solution.last_timestep + 1) if solution.actions_at(u)]
            unchecked = (
                f"; the actions at timestep {', '.join(map(str, later))} are never checked" if later else ""
            )
            return frames, Outcome(f"complete, score {t + 1}{unchecked}", None, True, t + 1)
    incomplete = scored(sc, "score -1 (incomplete)")
    frames.append(snapshot(world, solution.last_timestep + 1, end=True, score=incomplete))
    return frames, Outcome("accepted; the solution ends without fulfilling every order")


def scored(sc: Scenario, score: str) -> str | None:
    return score if sc.test in SCORED else None


def worklist_of(module: ModuleType, sc: Scenario) -> str:
    assert sc.robots is not None
    return module.worklist_text(sc.robots, sc.pallets, sc.orders, sc.capacity)


class Referee:
    """The verbatim referee, kept running in one Node process (vendor/ti-testbench/batch.mjs)."""

    def __enter__(self) -> Referee:
        self.proc = subprocess.Popen(
            ["node", str(BATCH)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        return self

    def __exit__(self, *exc: object) -> None:
        assert self.proc.stdin
        self.proc.stdin.close()
        self.proc.wait()

    def verdict(self, worklist: str, solution: str) -> dict:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps({"worklist": worklist, "solution": solution}) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())


def compare(ours: Outcome, reply: dict) -> tuple[str, bool]:
    """The referee's verdict as one line, and whether it agrees with ours."""
    if "threw" in reply:
        return f"threw an exception: {reply['threw']}", False
    ref = reply["ok"]
    v = ours.violation
    if ref["error"]:
        found = re.match(r"timestep (\d+): error (\w+):", ref["error"])
        same = bool(v and found and v.rule.referee == found.group(2) and v.timestep == int(found.group(1)))
        return f"rejected at {ref['error']}", same
    if v and not v.rule.referee:
        return f"accepted. {v.rule.name} is one of our stricter rules, so we differ by design", True
    said = f"complete, score {ref['score']}" if ref["completed"] else "accepted; ends incomplete"
    return said, not v and (ref["completed"], ref["score"]) == (ours.completed, ours.score)


# ------------------------------------------------------------------------------- drawing


def esc(s: object) -> str:
    return html.escape(str(s), quote=True)


def num(v: float) -> str:
    return f"{v:.1f}".removesuffix(".0")


def drawable(v: int) -> bool:
    return -3 <= v <= 63  # far-off targets, like undock 111 19, are named in a label instead


def crop(sc: Scenario, frames: list[Frame], stock: list[tuple[int, int, int]]) -> tuple[int, int, int, int]:
    """The grid window every frame shares: all robots, pallets and targets, plus a margin."""
    far_stock = sc.pallets == stock
    xs, ys = [], []
    for f in frames:
        for x, y, *_ in f.robots:
            xs.append(x)
            ys.append(y)
        for x, y, *_ in f.pallets:
            if not (far_stock and (x, y) == stock[0][:2]):
                xs.append(x)
                ys.append(y)
        for a in f.actions:
            if a.kind is not ActionKind.FULFILL and drawable(a.target.x) and drawable(a.target.y):
                xs.append(a.target.x)
                ys.append(a.target.y)
    x0, x1, y0, y1 = min(xs) - 1, max(xs) + 1, max(min(ys) - 1, -1), min(max(ys) + 1, 40)
    while x1 - x0 < 4:
        x0, x1 = x0 - 1, x1 + 1
    return x0, x1, y0, y1


def caption(f: Frame) -> list[str]:
    lines = []
    if f.idle_before:
        a, b = f.idle_before
        lines.append(f"(timestep {a} idle)" if a == b else f"(timesteps {a} to {b} idle)")
    if f.end:
        when = f"after timestep {f.t - 1}" if f.t else "before any timestep"
        return [*lines, when, "end state", *([f.score] if f.score else [])]
    return [
        *lines,
        f"timestep {f.t}",
        *(f"R{a.robot} {a.kind.name.lower()} {a.target.x} {a.target.y}" for a in f.actions),
    ]


# SVG attribute sets, shared by every frame.
HEAD = f'font-family="{SANS}" font-weight="700" font-size="13"'
ACTION = f'font-family="{MONO}" font-size="12"'
AXIS = f'font-family="{MONO}" font-size="10" fill="{MUTE}"'
NAME = f'text-anchor="middle" font-family="{SANS}" font-weight="700"'
LABEL = f'text-anchor="middle" font-family="{MONO}" font-weight="600" font-size="10"'
HALO = f'stroke="{CELL_FILL}" stroke-width="3" paint-order="stroke"'


def text(x: float, y: float, s: object, attrs: str) -> str:
    return f'<text x="{num(x)}" y="{num(y)}" {attrs}>{esc(s)}</text>'


def line(x1: float, y1: float, x2: float, y2: float, attrs: str) -> str:
    return f'<line x1="{num(x1)}" y1="{num(y1)}" x2="{num(x2)}" y2="{num(y2)}" {attrs}/>'


def rect(x: float, y: float, w: float, h: float, attrs: str) -> str:
    return f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}" {attrs}/>'


def draw_frame(
    f: Frame, box: tuple[int, int, int, int], ox: float, oy: float, width: float, cap_h: int
) -> list[str]:
    """One timestep: a caption listing its actions, over the grid window with them drawn on."""
    x0, x1, y0, y1 = box
    grid_top = oy + cap_h + AXIS_TOP

    def cx(x: int) -> float:
        return ox + AXIS_LEFT + (x - x0) * CELL + CELL / 2

    def cy(y: int) -> float:
        return grid_top + (y - y0) * CELL + CELL / 2

    def visible(x: int, y: int) -> bool:
        return x0 <= x <= x1 and y0 <= y <= y1

    # The frame and its caption.
    height = cap_h + AXIS_TOP + (y1 - y0 + 1) * CELL + 6
    border = f'stroke="{BRICK}" stroke-width="2"' if f.violation else f'stroke="{RULE}"'
    dash = ' stroke-dasharray="5 4"' if f.end else ""
    out = [rect(ox, oy, width, height, f'fill="{CELL_FILL}" {border}{dash}')]
    for i, s in enumerate(caption(f)):
        is_head = s.startswith(("timestep", "after", "before"))
        color = BRICK if f.violation and is_head else INK if is_head else MUTE
        out.append(
            text(ox + 8, oy + 16 + i * CAPTION_LINE, s, f'fill="{color}" {HEAD if is_head else ACTION}')
        )
    out.append(line(ox, oy + cap_h, ox + width, oy + cap_h, f'stroke="{RULE}"'))

    # The grid: zone rows tinted, off-grid cells dashed, axis numbers along the top and left.
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            if 0 <= x < 60 and 0 <= y < 40:
                fill = FULFILL_ROW if y == 0 else REFILL_ROW if y == 39 else CELL_FILL
                attrs = f'fill="{fill}" stroke="{GRID}"'
            else:
                attrs = f'fill="{OFF_GRID}" stroke="{GRID}" stroke-dasharray="3 3"'
            out.append(rect(cx(x) - CELL / 2, cy(y) - CELL / 2, CELL, CELL, attrs))
    out += [text(cx(x), grid_top - 5, x, f'text-anchor="middle" {AXIS}') for x in range(x0, x1 + 1)]
    out += [text(ox + AXIS_LEFT - 4, cy(y) + 4, y, f'text-anchor="end" {AXIS}') for y in range(y0, y1 + 1)]

    # Docking bars, then pallets, then robots on top.
    for rx, ry, _held, docked in f.robots:
        for p in docked:
            px, py = f.pallets[p][:2]
            bar = f'stroke="{INK}" stroke-width="3" stroke-linecap="round" opacity="0.35"'
            out.append(line(cx(rx), cy(ry), cx(px), cy(py), bar))
    for p, (px, py, stock, docked) in enumerate(f.pallets):
        if visible(px, py):
            edge = f'stroke="{INK}" stroke-width="{2.5 if docked else 1}"'
            out.append(rect(cx(px) - 13, cy(py) - 13, 26, 26, f'rx="2" fill="{PALLET}" {edge}'))
            out.append(text(cx(px), cy(py) + 1, f"P{p}", f'{NAME} font-size="10" fill="{INK}"'))
            stock_font = f'text-anchor="middle" font-family="{MONO}" font-size="8" fill="{INK}"'
            out.append(text(cx(px), cy(py) + 10, stock, stock_font))
    for r, (rx, ry, held, _docked) in enumerate(f.robots):
        if visible(rx, ry):
            out.append(f'<circle cx="{num(cx(rx))}" cy="{num(cy(ry))}" r="13" fill="{INK}"/>')
            out.append(text(cx(rx), cy(ry) + 4, f"R{r}", f'{NAME} font-size="11" fill="{PANEL}"'))
            if held:
                held_font = f'font-family="{SANS}" font-weight="700" font-size="11" fill="{GREEN}"'
                out.append(text(cx(rx) + 12, cy(ry) - 9, held, held_font))

    # Actions: arrows for moves (dashed for dragged pallets), dotted lines for the rest.
    culprit = f.violation.robot if f.violation else None
    for a in f.actions:
        if not 0 <= a.robot < len(f.robots):
            continue
        rx, ry = f.robots[a.robot][:2]
        tx, ty = a.target.x, a.target.y
        if a.kind is ActionKind.MOVE:
            color = BRICK if a.robot == culprit else INK
            if drawable(tx) and drawable(ty):
                out.append(arrow(cx(rx), cy(ry), cx(tx), cy(ty), color, dashed=False))
            for p in f.robots[a.robot][3]:
                px, py = f.pallets[p][:2]
                out.append(arrow(cx(px), cy(py), cx(px + tx - rx), cy(py + ty - ry), color, dashed=True))
            continue
        color = BRICK if a.robot == culprit else GREEN
        label = f'{LABEL} fill="{color}" {HALO}'
        word = a.kind.name.lower()
        if a.kind is not ActionKind.FULFILL and x0 - 1 <= tx <= x1 + 1 and y0 - 1 <= ty <= y1 + 1:
            (ax, ay), (bx, by) = trimmed(cx(rx), cy(ry), cx(tx), cy(ty), 14, 13)
            dotted = f'stroke="{color}" stroke-width="2" stroke-dasharray="2 3"'
            out.append(line(ax, ay, bx, by, dotted))
            label_y = cy(ry) - 15 if ry == ty else min(cy(ry), cy(ty)) - 14
            out.append(text((cx(rx) + cx(tx)) / 2, label_y, word, label))
        else:  # a fulfill (whose target is ignored), or a target too far off to draw
            where = "" if a.kind is ActionKind.FULFILL else f" ({tx}, {ty})"
            out.append(text(cx(rx), cy(ry) - 16, word + where, label))
    return out


def trimmed(
    x1: float, y1: float, x2: float, y2: float, start: float, end: float
) -> tuple[tuple[float, float], tuple[float, float]]:
    """The segment from (x1, y1) to (x2, y2), shortened at each end so it stops at a shape's edge."""
    dx, dy = x2 - x1, y2 - y1
    n = max((dx * dx + dy * dy) ** 0.5, 1)
    ux, uy = dx / n, dy / n
    return (x1 + ux * start, y1 + uy * start), (x2 - ux * end, y2 - uy * end)


def arrow(x1: float, y1: float, x2: float, y2: float, color: str, dashed: bool) -> str:
    """A move. Shifted a little to its right, so two moves in opposite directions (a swap) both show."""
    dx, dy = x2 - x1, y2 - y1
    n = max((dx * dx + dy * dy) ** 0.5, 1)
    ux, uy = dx / n, dy / n
    hx, hy = -uy, ux
    shift = 4
    sx, sy = x1 + ux * 14 + hx * shift, y1 + uy * 14 + hy * shift
    ex, ey = x2 - ux * 7 + hx * shift, y2 - uy * 7 + hy * shift
    head = " ".join(
        f"{num(px)},{num(py)}"
        for px, py in (
            (ex, ey),
            (ex - ux * 8 + hx * 4.5, ey - uy * 8 + hy * 4.5),
            (ex - ux * 8 - hx * 4.5, ey - uy * 8 - hy * 4.5),
        )
    )
    dash = ' stroke-dasharray="4 3"' if dashed else ""
    return (
        f'<line x1="{num(sx)}" y1="{num(sy)}" x2="{num(ex - ux * 6)}" y2="{num(ey - uy * 6)}" '
        f'stroke="{color}" stroke-width="2.2"{dash}/><polygon points="{head}" fill="{color}"/>'
    )


def draw(sc: Scenario, frames: list[Frame], stock: list[tuple[int, int, int]], alt: str) -> str:
    box = crop(sc, frames, stock)
    x0, x1, y0, y1 = box
    grid_w = AXIS_LEFT + (x1 - x0 + 1) * CELL + 6
    cap_lines = max(len(caption(f)) for f in frames)
    cap_h = 10 + cap_lines * CAPTION_LINE
    widths = [max(grid_w, 16 + MONO_CHAR * max(len(s) for s in caption(f))) for f in frames]
    height = cap_h + AXIS_TOP + (y1 - y0 + 1) * CELL + 6
    # Wrap frames into rows no wider than MAX_ROW.
    rows: list[list[int]] = [[]]
    used = 0.0
    for i, w in enumerate(widths):
        if rows[-1] and used + GAP + w > MAX_ROW:
            rows.append([])
            used = 0.0
        used += (GAP if rows[-1] else 0) + w
        rows[-1].append(i)
    total_w = max(sum(widths[i] for i in row) + GAP * (len(row) - 1) for row in rows) + 2 * GAP
    total_h = len(rows) * (height + GAP) + GAP
    body = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{num(total_w)}" height="{num(total_h)}" '
        f'viewBox="0 0 {num(total_w)} {num(total_h)}" role="img">',
        f"<title>{esc(alt)}</title>",
        f'<rect width="100%" height="100%" fill="{PANEL}"/>',
    ]
    for ri, row in enumerate(rows):
        ox = float(GAP)
        for i in row:
            body += draw_frame(frames[i], box, ox, GAP + ri * (height + GAP), widths[i], cap_h)
            ox += widths[i] + GAP
    body.append("</svg>")
    return "\n".join(body) + "\n"


# ------------------------------------------------------------------------------- the page


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()


def md_code(s: str) -> str:
    return "`" + s.replace("`", "'") + "`"


def page(module: ModuleType, scs: list[Scenario], img: Path, referee: Referee) -> tuple[str, int]:
    """The README, and how many scenarios the referee disagrees on (0 unless something's wrong)."""
    stock = list(module.STOCK)
    md = [
        "# Rule scenarios, drawn",
        "",
        "<!-- Generated by scripts/draw_rule_scenarios.py from tests/test_sim_rules.py; don't edit. -->",
        "",
        "Every scenario in [`tests/test_sim_rules.py`](../../tests/test_sim_rules.py), drawn so it can be "
        "reviewed by looking rather than by decoding coordinates. Regenerate after changing that file:",
        "",
        "```bash",
        "PYTHONPATH=src python3 scripts/draw_rule_scenarios.py",
        "```",
        "",
        "**How to read a picture.** Each frame is the state at the start of a timestep, with that "
        "timestep's actions drawn on it (`R0 move 11 20` is robot 0 moving to (11, 20)). y grows "
        "downward: row 0, the fulfillment row, is blue, and row 39, the replenishment row, is green.",
        "",
        "- Black circles are robots, with the units each holds in green. Tan squares are pallets, "
        "with their stock below the name; a docked pallet has a thick border and a grey bar to its robot.",
        "- An arrow is a move; a dashed arrow is a docked pallet dragged along. A dotted green line "
        "is a pick, dock or undock aimed at a cell. Dashed cells are off the grid.",
        "- A frame outlined in red is the timestep the simulator rejected, and the action that "
        "broke the rule is drawn in red. A dashed frame is the end state.",
        "",
        "The frames come from running each scenario through our own simulator, so they show what "
        "the code under test did. Under each picture is the **referee's** verdict on the same files, "
        "from the verbatim engine in [`vendor/ti-testbench/`](../../vendor/ti-testbench/), and whether it "
        "agrees with ours. It accepts our stricter rules by design; any other difference is marked "
        "**DISAGREES**.",
        "",
    ]
    groups = list(dict.fromkeys(s.group for s in scs))
    md += ["**Contents:** " + " · ".join(f"[{g}](#{slug(g)})" for g in groups), ""]
    group = None
    used: Counter[str] = Counter()
    disagreements = 0
    for sc in scs:
        if sc.group != group:
            group = sc.group
            md += [f"## {group}", ""]
        md += [f"### {sc.title}", "", f"{md_code(sc.test)}", ""]
        if sc.note:
            md += [sc.note, ""]
        if sc.robots is None:
            md += ["Builds its scenario in code rather than from a worklist, so there's nothing to draw.", ""]
            md += asserts_block(sc)
            continue
        frames, outcome = play(module, sc)
        said, agrees = compare(outcome, referee.verdict(worklist_of(module, sc), sc.solution))
        disagreements += not agrees
        context = []
        if sc.pallets == stock:
            context.append("plus a stock pallet P0 at (30, 30), off the picture")
        context.append(
            "orders: " + ", ".join(f"[{o}]" for o in sc.orders) + " (SKUs)" if sc.orders else "no orders"
        )
        if sc.capacity != 100:
            context.append(f"pallet capacity {sc.capacity}")
        context_line = "; ".join(context)
        md += ["*" + context_line[0].upper() + context_line[1:] + ".*", ""]
        if frames:
            name = slug(sc.test)
            used[name] += 1
            if used[name] > 1:
                name += f"-{used[name]}"
            (img / f"{name}.svg").write_text(draw(sc, frames, stock, f"{sc.title}: {outcome.text}"))
            md += [f"![{sc.title}, one frame per timestep](img/{name}.svg)", ""]
        md += [f"**Our simulator:** {outcome.text}.", ""]
        md += [f"**Referee:** {said.rstrip('.')}. " + ("Agrees." if agrees else "**DISAGREES**"), ""]
        if sc.expects:
            md += [f"**The test expects:** {sc.expects}.", ""]
        md += asserts_block(sc)
        md += [
            "<details><summary>Solution file</summary>",
            "",
            "```",
            sc.solution or "(empty)",
            "```",
            "",
            "</details>",
            "",
        ]
    return "\n".join(md).rstrip() + "\n", disagreements


def asserts_block(sc: Scenario) -> list[str]:
    if not sc.asserts:
        return []
    return ["**The test asserts:**", "", "```python", *sc.asserts, "```", ""]


def main() -> None:
    module, src = load_tests()
    img = OUT / "img"
    if img.exists():
        shutil.rmtree(img)  # so a removed scenario leaves no stale picture behind
    img.mkdir(parents=True)
    with Referee() as referee:
        text, disagreements = page(module, scenarios(module, src), img, referee)
    (OUT / "README.md").write_text(text)
    print(f"wrote {OUT / 'README.md'} and {len(list(img.glob('*.svg')))} pictures")
    if disagreements:
        print(f"warning: the referee disagrees on {disagreements} scenario(s); see DISAGREES in the README")


if __name__ == "__main__":
    main()
