"""Golden solutions: did this change alter any solution file?

A *case* is a name and a zero-argument callable that returns `(solution_text, score)`.
This module knows nothing about which solvers exist: case modules sit next to the solvers
(`naive/golden_cases.py`, and `fleet/golden_cases.py` once the fleet solvers are on main)
and each defines `cases() -> list[Case]`.

    PYTHONPATH=src python3 -m warehouse.golden record  [--only GLOB ...] [--workers N]
    PYTHONPATH=src python3 -m warehouse.golden check   [--only GLOB ...] [--tier fast|full] [--referee]
    PYTHONPATH=src python3 -m warehouse.golden compare --base REF [--only GLOB ...] [--coverage FILE]
    PYTHONPATH=src python3 -m warehouse.golden diff NAME [--base REF]

`compare` is the refactor command: it runs the cases at REF in a temporary `git worktree`
and in the working tree, and prints one row per case. Nothing needs recording first.
Solution text is the unit of identity (its SHA-256), not the score: two runs can tie and
still differ. Everything is written to temporary directories, never to `solutions/`.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from warehouse.errors import LocatedError
from warehouse.parser import load_worklist
from warehouse.sim.actions import parse_solution
from warehouse.sim.simulate import simulate

REPO = Path(__file__).resolve().parents[2]
DEFAULT_WORKLIST = Path("worklists/BIG_ORDER.txt")
MANIFEST_PATH = Path("golden/manifest.json")
TIERS = ("fast", "full")

# Modules that define `cases()`. Absent ones are skipped, so the same engine runs at older commits.
CASE_MODULES = ("naive.golden_cases", "fleet.golden_cases")

# Files copied into a `compare` worktree, because they may not exist at REF: the engine, the cases,
# and the worklists the cases read from golden/ (but not the manifest: `compare` doesn't use it).
OVERLAY = ("src/warehouse/golden.py", *(m.replace(".", "/") + ".py" for m in CASE_MODULES))
OVERLAY_GLOBS = ("golden/*.txt",)

SAME, DIFFERENT, UNBUILDABLE, UNRECORDED = "SAME", "DIFFERENT", "UNBUILDABLE", "UNRECORDED"


@dataclass(frozen=True)
class Case:
    """One reproducible run. `build` must be picklable (a module-level function or a `functools.partial`)."""

    name: str
    build: Callable[[], tuple[str, int]]
    tier: str = "full"  # "fast" is under about 5 s
    worklist: Path = DEFAULT_WORKLIST


@dataclass(frozen=True)
class Result:
    """What running one case produced. `error` is set (and the rest is empty) if it couldn't run."""

    name: str
    sha256: str = ""
    score: int = 0
    follows: int = 0
    swaps: int = 0
    seconds: float = 0.0
    error: str = ""

    def entry(self) -> dict[str, object]:
        return {"sha256": self.sha256, "score": self.score, "follows": self.follows, "swaps": self.swaps}


# --- counting -------------------------------------------------------------------------------------


def count_passes(solution_text: str, worklist_path: Path | str = DEFAULT_WORKLIST) -> tuple[int, int]:
    """Returns (follows, swaps) in a solution, reading the file alone.

    A follow is a robot stepping into the cell another robot leaves in the same timestep,
    going elsewhere: the rules allow it. A swap is two robots trading cells head-on: the
    referee accepts it, but it is one of its validator gaps. Pallets aren't considered.
    """
    wl = load_worklist(worklist_path)
    pos = {r.id: tuple(r.position) for r in wl.robots}
    moves: dict[int, dict[int, tuple[int, int]]] = defaultdict(dict)
    for line in solution_text.splitlines():
        t, r, kind, x, y = line.split()
        if kind == "move":
            moves[int(t)][int(r)] = (int(x), int(y))
    follows = swaps = 0
    for t in sorted(moves):
        leaving = {pos[r]: r for r in moves[t]}
        for r, to in moves[t].items():
            other = leaving.get(to)
            if other is not None and other != r:
                if moves[t][other] == pos[r]:
                    swaps += 1  # counted once from each side
                else:
                    follows += 1
        pos.update(moves[t])
    return follows, swaps // 2


# --- running --------------------------------------------------------------------------------------


def run_case(case: Case, out_dir: Path | None = None) -> Result:
    """Run one case. If `out_dir` is given, the solution text is written to `out_dir/NAME.txt`."""
    start = time.perf_counter()
    try:
        text, score = case.build()
        follows, swaps = count_passes(text, case.worklist)
    except Exception as exc:  # any failure to build a case is a result to report, not a crash
        return Result(case.name, error=f"{type(exc).__name__}: {exc}")
    if out_dir is not None:
        (out_dir / f"{case.name}.txt").write_text(text, encoding="utf-8")
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return Result(case.name, sha, score, follows, swaps, time.perf_counter() - start)


def _run_case_in_worker(args: tuple[Case, Path | None]) -> Result:
    return run_case(*args)


def run_cases(cases: Sequence[Case], workers: int = 1, out_dir: Path | None = None) -> list[Result]:
    """Run cases (in a process pool if `workers` > 1). Results come back sorted by name."""
    jobs = [(c, out_dir) for c in cases]
    if workers > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_run_case_in_worker, jobs))
    else:
        results = [_run_case_in_worker(job) for job in jobs]
    return sorted(results, key=lambda r: r.name)


def load_cases(modules: Iterable[str] = CASE_MODULES) -> list[Case]:
    """Every case from the case modules that exist, sorted by name. Duplicated names are an error."""
    cases: list[Case] = []
    for module in modules:
        try:
            cases.extend(importlib.import_module(module).cases())
        except ModuleNotFoundError as exc:
            if exc.name is None or not module.startswith(
                exc.name
            ):  # only "the case module is absent" is fine
                raise
    names = [c.name for c in cases]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate case names: {sorted({n for n in names if names.count(n) > 1})}")
    return sorted(cases, key=lambda c: c.name)


def select(cases: Iterable[Case], only: Sequence[str] = (), tier: str = "full") -> list[Case]:
    """Cases matching any `only` glob (all if none), and in the tier ("fast" keeps only fast cases)."""
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {TIERS}, not {tier!r}")
    return [
        c
        for c in cases
        if (tier == "full" or c.tier == "fast")
        and (not only or any(fnmatch.fnmatchcase(c.name, p) for p in only))
    ]


# --- the manifest ---------------------------------------------------------------------------------


def write_manifest(path: Path, results: Iterable[Result]) -> None:
    """Merge results into the manifest at `path` (entries for cases not run are kept). Keys are sorted."""
    manifest = read_manifest(path)
    for r in results:
        if r.error:
            raise ValueError(f"cannot record {r.name}: {r.error}")
        manifest[r.name] = r.entry()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_manifest(path: Path) -> dict[str, dict[str, object]]:
    """The recorded entries, or none at all if nothing has been recorded yet."""
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


# --- comparing ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Verdict:
    name: str
    status: str
    detail: str = ""


def compare(base: Sequence[Result], new: Sequence[Result]) -> list[Verdict]:
    """Match two result sets by name. A case that can't be built on either side is UNBUILDABLE."""
    old, cur = {r.name: r for r in base}, {r.name: r for r in new}
    verdicts = []
    for name in sorted(old.keys() | cur.keys()):
        a, b = old.get(name), cur.get(name)
        if a is None or b is None or a.error or b.error:
            side, broken = ("base", a) if a is None or a.error else ("new", b)
            reason = broken.error if broken else "no such case"
            verdicts.append(Verdict(name, UNBUILDABLE, f"not buildable at {side}: {reason}"))
        elif a.entry() == b.entry():
            verdicts.append(Verdict(name, SAME))
        else:
            verdicts.append(Verdict(name, DIFFERENT, _describe_change(a, b)))
    return verdicts


def check(manifest: dict[str, dict[str, object]], results: Sequence[Result]) -> list[Verdict]:
    """Compare results against the manifest. A case with no entry is UNRECORDED."""
    verdicts = []
    for r in results:
        want = manifest.get(r.name)
        if r.error:
            verdicts.append(Verdict(r.name, UNBUILDABLE, r.error))
        elif want is None:
            verdicts.append(Verdict(r.name, UNRECORDED, "run `record` to add it"))
        elif r.entry() == want:
            verdicts.append(Verdict(r.name, SAME))
        else:
            recorded = Result(r.name, **want)  # type: ignore[arg-type]
            verdicts.append(Verdict(r.name, DIFFERENT, _describe_change(recorded, r)))
    return verdicts


def _describe_change(a: Result, b: Result) -> str:
    parts = [f"score {a.score:,} -> {b.score:,}" if a.score != b.score else f"score {a.score:,} (same)"]
    if (a.follows, a.swaps) != (b.follows, b.swaps):
        parts.append(f"follows {a.follows} -> {b.follows}, swaps {a.swaps} -> {b.swaps}")
    return ", ".join(parts) + f"; sha {a.sha256[:8]} -> {b.sha256[:8]}"


def first_difference(a: str, b: str, context: int = 3) -> str | None:
    """Describe where two solution texts first diverge: the timestep and a few lines either side.

    Returns None if they are identical.
    """
    left, right = a.splitlines(), b.splitlines()
    index = next(
        (i for i, (x, y) in enumerate(zip(left, right, strict=False)) if x != y),
        None if len(left) == len(right) else min(len(left), len(right)),
    )
    if index is None:
        return None
    first = (left[index : index + 1] or right[index : index + 1])[0]
    lines = [f"first difference at timestep {first.split()[0]} (line {index + 1})"]
    lo = max(0, index - context)
    for label, side in (("base", left), ("new", right)):
        lines.append(f"--- {label}")
        for i in range(lo, min(len(side), index + context + 1)):
            lines.append(f"{'>' if i == index else ' '} {i + 1:>7}  {side[i]}")
        if index >= len(side):
            lines.append(f"> {'':>7}  (file ends after line {len(side)})")
    return "\n".join(lines)


def format_table(verdicts: Sequence[Verdict], results: dict[str, Result] | None = None) -> str:
    width = max((len(v.name) for v in verdicts), default=4)
    lines = [f"{'case':<{width}}  {'status':<11}  detail"]
    for v in verdicts:
        seconds = results[v.name].seconds if results and v.name in results else 0.0
        suffix = f"  ({seconds:.1f}s)" if seconds >= 0.1 else ""
        lines.append(f"{v.name:<{width}}  {v.status:<11}  {v.detail}{suffix}".rstrip())
    counts = {s: sum(v.status == s for v in verdicts) for s in (SAME, DIFFERENT, UNBUILDABLE, UNRECORDED)}
    lines.append(", ".join(f"{n} {s}" for s, n in counts.items() if n))
    return "\n".join(lines)


# --- referee --------------------------------------------------------------------------------------


def referee_problems(cases: Sequence[Case], results: Sequence[Result], solutions: Path) -> list[str]:
    """Score each solution file with the vendored referee and our simulator; both must match the record.

    Never contacts the testbench's server: `vendor/ti-testbench/cli.mjs` runs the rules engine locally.
    """
    by_name = {c.name: c for c in cases}
    problems = []
    for r in results:
        if r.error:
            continue
        path, worklist = solutions / f"{r.name}.txt", by_name[r.name].worklist
        report = subprocess.run(
            ["node", str(REPO / "vendor/ti-testbench/cli.mjs"), str(path), str(worklist)],
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            ref = json.loads(report.stdout)
        except json.JSONDecodeError:
            problems.append(f"{r.name}: the referee printed no report: {report.stderr.strip()[:200]}")
            continue
        if ref.get("error") or not ref.get("completed") or ref.get("score") != r.score:
            problems.append(f"{r.name}: referee says {ref} but the recorded score is {r.score}")
        wl = load_worklist(worklist)
        try:
            ours = simulate(
                wl, parse_solution(path.read_text(encoding="utf-8"), len(wl.robots)), allow_swaps=r.swaps > 0
            )
        except LocatedError as exc:  # the solution file doesn't even parse
            problems.append(f"{r.name}: our simulator can't read it: {exc.render()}")
            continue
        if ours.violation is not None or not ours.completed or ours.score != r.score:
            problems.append(
                f"{r.name}: our simulator disagrees (violation {ours.violation}, score {ours.score})"
            )
    return problems


# --- coverage -------------------------------------------------------------------------------------


def uncovered_lines(target: Path, only: Sequence[str], tier: str) -> list[int]:
    """Lines of `target` that no selected case executes.

    Runs the cases serially in a fresh process under coverage.py, so imports are traced too
    (a lazy import of `coverage` here would miss every line that ran at import time).
    """
    target = target.resolve()
    with tempfile.TemporaryDirectory(prefix="golden-cov-") as tmp:
        tmp_dir = Path(tmp)
        rcfile = tmp_dir / "coveragerc"
        rcfile.write_text("[run]\n", encoding="utf-8")  # ignore pyproject's settings
        data, report = tmp_dir / "data", tmp_dir / "report.json"
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO / "src"), str(REPO)])}
        run = [sys.executable, "-m", "warehouse.golden", "run", "--out", str(tmp_dir / "out"), "--tier", tier]
        run += ["--workers", "1"] + (["--only", *only] if only else [])
        coverage = [sys.executable, "-m", "coverage"]
        for command in (
            [
                *coverage,
                "run",
                f"--rcfile={rcfile}",
                f"--data-file={data}",
                f"--include={target}",
                "-m",
                *run[2:],
            ],
            [
                *coverage,
                "json",
                f"--rcfile={rcfile}",
                f"--data-file={data}",
                f"--include={target}",
                "-o",
                str(report),
            ],
        ):
            proc = subprocess.run(command, cwd=REPO, env=env, capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"coverage failed (is it installed?):\n{proc.stderr[-1000:]}")
        files = json.loads(report.read_text(encoding="utf-8"))["files"]
        return sorted(line for entry in files.values() for line in entry["missing_lines"])


def _ranges(lines: Sequence[int]) -> str:
    runs: list[list[int]] = []
    for n in lines:
        if runs and runs[-1][1] == n - 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


# --- compare at another commit --------------------------------------------------------------------


def run_at_ref(ref: str, only: Sequence[str], tier: str, workers: int, out_dir: Path) -> list[Result]:
    """Run the selected cases at git `ref`, in a temporary worktree with the engine and cases overlaid."""
    with tempfile.TemporaryDirectory(prefix="golden-worktree-") as tmp:
        tree = Path(tmp) / "tree"
        subprocess.run(
            ["git", "-C", str(REPO), "worktree", "add", "--detach", str(tree), ref],
            check=True,
            capture_output=True,
            text=True,
        )
        try:
            wanted = [REPO / rel for rel in OVERLAY] + [p for g in OVERLAY_GLOBS for p in REPO.glob(g)]
            for source in wanted:
                if source.exists():
                    target = tree / source.relative_to(REPO)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
            results_file = out_dir / "results.json"
            command = [sys.executable, "-m", "warehouse.golden", "run", "--out", str(out_dir)]
            command += ["--tier", tier, "--workers", str(workers)]
            if only:
                command += ["--only", *only]
            env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tree / "src"), str(tree)])}
            proc = subprocess.run(command, cwd=tree, env=env, capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"running the cases at {ref} failed:\n{proc.stderr[-2000:]}")
            return [Result(**row) for row in json.loads(results_file.read_text(encoding="utf-8"))]
        finally:
            subprocess.run(
                ["git", "-C", str(REPO), "worktree", "remove", "--force", str(tree)],
                check=False,
                capture_output=True,
            )


# --- command line ---------------------------------------------------------------------------------


def _common(sub: argparse.ArgumentParser, tier: bool = True) -> None:
    sub.add_argument(
        "--only", nargs="+", default=[], metavar="GLOB", help="case names to run (fnmatch globs)"
    )
    if tier:
        sub.add_argument("--tier", choices=TIERS, default="full", help="'fast' runs only the fast cases")
    sub.add_argument(
        "--workers", type=int, default=os.cpu_count() or 1, help="processes (default: all cores)"
    )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m warehouse.golden", description=__doc__.split("\n\n")[0])
    ap.add_argument("--manifest", type=Path, default=MANIFEST_PATH, help=f"default {MANIFEST_PATH}")
    sub = ap.add_subparsers(dest="command", required=True)
    _common(sub.add_parser("record", help="run cases and write the manifest"), tier=False)
    p = sub.add_parser("check", help="run cases and compare with the manifest; exit 1 on a mismatch")
    _common(p)
    p.add_argument(
        "--referee", action="store_true", help="also score each file with the referee and our simulator"
    )
    p = sub.add_parser("compare", help="compare the working tree with another commit (the refactor command)")
    _common(p)
    p.add_argument("--base", required=True, help="git ref to compare against, e.g. origin/main")
    p.add_argument(
        "--referee", action="store_true", help="also score each file with the referee and our simulator"
    )
    p.add_argument(
        "--coverage", type=Path, metavar="FILE", help="list lines of FILE no selected case executes"
    )
    p = sub.add_parser("diff", help="show where one case's solution first differs from another commit's")
    p.add_argument("name")
    p.add_argument("--base", default="HEAD", help="git ref (default HEAD: your uncommitted changes)")
    p = sub.add_parser("run", help=argparse.SUPPRESS)  # used by `compare` inside the worktree
    _common(p)
    p.add_argument("--out", type=Path, required=True)
    return ap


def _selected(args: argparse.Namespace) -> list[Case]:
    return select(load_cases(), args.only, getattr(args, "tier", "full"))


def _print_referee(cases: Sequence[Case], results: Sequence[Result], solutions: Path) -> bool:
    problems = referee_problems(cases, results, solutions)
    for p in problems:
        print(f"referee: {p}", file=sys.stderr)
    print("referee and simulator: " + ("all agree" if not problems else f"{len(problems)} problem(s)"))
    return not problems


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    os.chdir(REPO)  # case worklists and the manifest are paths relative to the repository root
    if args.command == "diff":
        return _cmd_diff(args)
    cases = _selected(args)
    if not cases:
        print("no cases selected", file=sys.stderr)
        return 1
    if args.command == "run":
        args.out.mkdir(parents=True, exist_ok=True)
        results = run_cases(cases, args.workers, args.out)
        (args.out / "results.json").write_text(json.dumps([r.__dict__ for r in results]), encoding="utf-8")
        return 0
    with tempfile.TemporaryDirectory(prefix="golden-") as tmp:
        out = Path(tmp)
        if args.command == "record":
            results = run_cases(cases, args.workers)
            write_manifest(args.manifest, results)
            print(f"recorded {len(results)} case(s) in {args.manifest}")
            return 0
        results = run_cases(cases, args.workers, out)
        by_name = {r.name: r for r in results}
        if args.command == "check":
            verdicts = check(read_manifest(args.manifest), results)
            failed = any(v.status != SAME for v in verdicts)
        else:
            base_out = out / "base"
            base_out.mkdir()
            base = run_at_ref(args.base, args.only, args.tier, args.workers, base_out)
            verdicts = compare(base, results)
            failed = any(v.status == DIFFERENT for v in verdicts)
            if args.coverage:
                missing = uncovered_lines(args.coverage, args.only, args.tier)
                print(
                    f"\n{args.coverage}: {len(missing)} line(s) no selected case executes: {_ranges(missing)}"
                )
        print(format_table(verdicts, by_name))
        if args.referee and not _print_referee(cases, results, out):
            failed = True
        return 1 if failed else 0


def _cmd_diff(args: argparse.Namespace) -> int:
    cases = select(load_cases(), [args.name])
    if not cases:
        print(f"no case named {args.name!r}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="golden-") as tmp:
        new_out, base_out = Path(tmp) / "new", Path(tmp) / "base"
        new_out.mkdir()
        base_out.mkdir()
        run_cases(cases, 1, new_out)
        base = run_at_ref(args.base, [args.name], "full", 1, base_out)
        if base[0].error:
            print(f"not buildable at {args.base}: {base[0].error}", file=sys.stderr)
            return 1
        new_file = new_out / f"{args.name}.txt"
        if not new_file.exists():
            print("not buildable in the working tree", file=sys.stderr)
            return 1
        text = first_difference((base_out / f"{args.name}.txt").read_text(), new_file.read_text())
        print(text or "identical")
        return 0 if text is None else 1


if __name__ == "__main__":
    # Run the importable copy: case modules import `warehouse.golden`, and `Case` must be one class.
    from warehouse.golden import main as _main

    raise SystemExit(_main())
