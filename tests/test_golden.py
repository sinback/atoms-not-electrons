"""Tests for the golden-solution engine (`warehouse.golden`): running, recording, comparing, the CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from functools import partial
from pathlib import Path

import pytest

from warehouse import golden
from warehouse.golden import (
    DIFFERENT,
    SAME,
    UNBUILDABLE,
    UNRECORDED,
    Case,
    Result,
    Verdict,
    check,
    compare,
    count_passes,
    first_difference,
    format_table,
    load_cases,
    read_manifest,
    run_case,
    run_cases,
    select,
    write_manifest,
)

REPO = Path(__file__).resolve().parent.parent
TINY = REPO / "golden/tiny_worklist.txt"


def make_text(text: str, score: int = 7) -> tuple[str, int]:
    return text, score


def broken() -> tuple[str, int]:
    raise TypeError("Tuning() got an unexpected keyword argument 'inner_endless'")


def case(name: str, text: str = "0 0 move 1 1\n", tier: str = "full") -> Case:
    return Case(name, partial(make_text, text), tier, TINY)


def result(name: str = "a", sha: str = "aa", score: int = 5, **kw: int) -> Result:
    return Result(name, sha, score, kw.get("follows", 0), kw.get("swaps", 0))


# --- counting follows and swaps ---------------------------------------------------------------------


@pytest.fixture
def adjacent_robots(tmp_path: Path) -> Path:
    """TINY with its two robots next to each other, at (5, 20) and (6, 20)."""
    path = tmp_path / "adjacent.txt"
    path.write_text(TINY.read_text().replace("12 10\n", "6 20\n", 1))
    return path


def test_a_head_on_trade_is_a_swap_and_not_a_follow(adjacent_robots: Path) -> None:
    assert count_passes("0 0 move 6 20\n0 1 move 5 20\n", adjacent_robots) == (0, 1)


def test_stepping_into_a_cell_just_left_is_a_follow(adjacent_robots: Path) -> None:
    # Robot 1 leaves (6, 20) for (7, 20) while robot 0 steps into it; the next timestep repeats it.
    text = "0 1 move 7 20\n0 0 move 6 20\n1 1 move 8 20\n1 0 move 7 20\n"
    assert count_passes(text, adjacent_robots) == (2, 0)


def test_other_actions_and_solo_moves_count_for_nothing(adjacent_robots: Path) -> None:
    assert count_passes("0 0 move 5 19\n1 1 pick 0 1\n", adjacent_robots) == (0, 0)


# --- running ----------------------------------------------------------------------------------------


def test_a_case_result_carries_the_hash_of_the_solution_text(tmp_path: Path) -> None:
    r = run_case(case("one"), tmp_path)
    assert (r.score, r.error, r.follows, r.swaps) == (7, "", 0, 0)
    assert len(r.sha256) == 64
    assert (tmp_path / "one.txt").read_text() == "0 0 move 1 1\n"
    assert run_case(case("two", "0 0 move 1 2\n")).sha256 != r.sha256  # same score, different file


def test_a_case_that_cannot_be_built_is_a_result_not_a_crash() -> None:
    r = run_case(Case("gone", broken))
    assert r.error.startswith("TypeError") and "inner_endless" in r.error


def test_workers_do_not_change_the_results() -> None:
    cases = [case(f"c{i}", f"0 0 move {i} 1\n") for i in range(6)]
    serial = run_cases(cases, workers=1)
    assert run_cases(cases, workers=3) == [r for r in serial] or [
        r.entry() for r in run_cases(cases, workers=3)
    ] == [r.entry() for r in serial]
    assert [r.name for r in serial] == sorted(c.name for c in cases)


# --- selecting and loading --------------------------------------------------------------------------


def test_select_filters_by_glob_and_tier() -> None:
    cases = [case("rings-a", tier="fast"), case("rings-b"), case("lanes-a", tier="fast")]
    assert [c.name for c in select(cases, ["rings-*"])] == ["rings-a", "rings-b"]
    assert [c.name for c in select(cases, ["rings-*", "lanes-*"], "fast")] == ["rings-a", "lanes-a"]
    assert len(select(cases)) == 3
    with pytest.raises(ValueError, match="tier"):
        select(cases, tier="slow")


def test_load_cases_skips_an_absent_module_but_not_a_broken_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "good_cases.py").write_text(
        "from warehouse.golden import Case\ndef cases():\n    return [Case('z', None), Case('a', None)]\n"
    )
    (tmp_path / "bad_cases.py").write_text("import not_a_real_dependency\n")
    (tmp_path / "dup_cases.py").write_text(
        "from warehouse.golden import Case\ndef cases():\n    return [Case('a', None)]\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    assert [c.name for c in load_cases(["pkg_that_is_absent.golden_cases", "good_cases"])] == ["a", "z"]
    with pytest.raises(ModuleNotFoundError, match="not_a_real_dependency"):
        load_cases(["bad_cases"])
    with pytest.raises(ValueError, match="duplicate case names"):
        load_cases(["good_cases", "dup_cases"])


def test_the_real_case_names_are_unique_and_every_case_has_a_tier() -> None:
    cases = load_cases()
    assert {c.tier for c in cases} <= set(golden.TIERS)
    assert any(c.name.startswith("submission-1") for c in cases)


# --- the manifest -----------------------------------------------------------------------------------


def test_the_manifest_round_trips_merges_and_is_sorted(tmp_path: Path) -> None:
    path = tmp_path / "sub/manifest.json"
    write_manifest(path, [result("b"), result("a")])
    write_manifest(path, [result("c", score=9)])
    manifest = read_manifest(path)
    assert list(manifest) == ["a", "b", "c"]
    assert manifest["c"] == {"sha256": "aa", "score": 9, "follows": 0, "swaps": 0}
    assert path.read_text().endswith("}\n")


def test_recording_refuses_a_case_that_could_not_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot record gone"):
        write_manifest(tmp_path / "m.json", [Result("gone", error="TypeError: no")])


# --- comparing --------------------------------------------------------------------------------------


def test_compare_classifies_every_case() -> None:
    base = [result("same"), result("diff", sha="01"), Result("removed-knob"), result("only-base")]
    new = [result("same"), result("diff", sha="02", score=6), Result("removed-knob", error="TypeError: x")]
    by_name = {v.name: v for v in compare(base, new)}
    assert by_name["same"].status == SAME
    assert by_name["diff"].status == DIFFERENT and "5 -> 6" in by_name["diff"].detail
    assert by_name["removed-knob"].status == UNBUILDABLE and "new" in by_name["removed-knob"].detail
    assert by_name["only-base"].status == UNBUILDABLE and "no such case" in by_name["only-base"].detail
    gone_at_base = compare([Result("k", error="TypeError: y")], [result("k")])[0]
    assert gone_at_base.status == UNBUILDABLE and "base" in gone_at_base.detail


def test_a_changed_hash_with_the_same_score_is_different() -> None:
    (verdict,) = compare([result(sha="01")], [result(sha="02")])
    assert verdict.status == DIFFERENT and "(same)" in verdict.detail


def test_a_changed_swap_count_is_reported() -> None:
    (verdict,) = compare([result(sha="01")], [result(sha="02", swaps=2, follows=1)])
    assert "swaps 0 -> 2" in verdict.detail


def test_check_against_a_manifest() -> None:
    manifest = {"same": result("same").entry(), "diff": result("diff", sha="01").entry()}
    verdicts = check(
        manifest,
        [result("same"), result("diff", sha="02"), result("new"), Result("gone", error="TypeError: z")],
    )
    assert [v.status for v in verdicts] == [SAME, DIFFERENT, UNRECORDED, UNBUILDABLE]


def test_the_table_ends_with_a_tally() -> None:
    table = format_table(
        [Verdict("a", SAME), Verdict("long-name", DIFFERENT, "x")], {"a": Result("a", seconds=2.5)}
    )
    assert "(2.5s)" in table and table.splitlines()[-1] == "1 SAME, 1 DIFFERENT"


# --- the first difference ---------------------------------------------------------------------------


def lines(*rows: str) -> str:
    return "".join(r + "\n" for r in rows)


def test_first_difference_names_the_timestep() -> None:
    a = lines("0 0 move 1 1", "1 0 move 1 2", "2 0 move 1 3", "3 0 move 1 4")
    b = lines("0 0 move 1 1", "1 0 move 1 2", "2 0 move 2 2", "3 0 move 2 3")
    text = first_difference(a, b, context=1)
    assert text is not None and text.startswith("first difference at timestep 2 (line 3)")
    assert ">       3  2 0 move 1 3" in text and ">       3  2 0 move 2 2" in text
    assert "3 0 move 1 4" in text  # one line of context after


def test_first_difference_when_one_file_is_a_prefix_of_the_other() -> None:
    short, long = lines("0 0 move 1 1"), lines("0 0 move 1 1", "1 0 move 1 2")
    assert "timestep 1" in (first_difference(short, long) or "")
    assert "file ends after line 1" in (first_difference(short, long) or "")
    assert "timestep 1" in (first_difference(long, short) or "")


def test_identical_files_have_no_first_difference() -> None:
    assert first_difference(lines("0 0 move 1 1"), lines("0 0 move 1 1")) is None


# --- the referee ------------------------------------------------------------------------------------


def real_cases() -> list[Case]:
    return select(load_cases(), ["naive-*-tiny"])


def test_referee_and_simulator_agree_with_the_recorded_scores(tmp_path: Path) -> None:
    cases = real_cases()
    results = run_cases(cases, 1, tmp_path)
    assert golden.referee_problems(cases, results, tmp_path) == []


def test_referee_catches_a_wrong_recorded_score(tmp_path: Path) -> None:
    cases = real_cases()[:1]
    (r,) = run_cases(cases, 1, tmp_path)
    wrong = Result(r.name, r.sha256, r.score + 1, r.follows, r.swaps)
    problems = golden.referee_problems(cases, [wrong, Result("skipped", error="x")], tmp_path)
    assert len(problems) == 2 and "referee says" in problems[0] and "our simulator disagrees" in problems[1]


def test_referee_reports_a_solution_it_cannot_score(tmp_path: Path) -> None:
    (tmp_path / "junk.txt").write_text("not a solution\n")
    problems = golden.referee_problems([case("junk")], [Result("junk", "aa", 1)], tmp_path)
    assert problems and "junk" in problems[0]


# --- the command line -------------------------------------------------------------------------------


def test_record_then_check_then_a_changed_manifest_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    manifest = tmp_path / "m.json"
    args = ["--manifest", str(manifest)]
    assert golden.main([*args, "check", "--only", "naive-*-tiny"]) == 1  # nothing recorded yet
    assert "UNRECORDED" in capsys.readouterr().out
    assert golden.main([*args, "record", "--only", "naive-*-tiny", "--workers", "2"]) == 0
    assert golden.main([*args, "check", "--tier", "fast", "--referee"]) == 0
    assert "all agree" in capsys.readouterr().out

    tampered = json.loads(manifest.read_text())
    tampered["naive-milk-run-tiny"]["sha256"] = "0" * 64
    manifest.write_text(json.dumps(tampered))
    assert golden.main([*args, "check", "--tier", "fast"]) == 1
    assert "DIFFERENT" in capsys.readouterr().out


def test_two_records_with_different_worker_counts_give_identical_manifests(tmp_path: Path) -> None:
    for workers, name in ((1, "one.json"), (3, "three.json")):
        assert golden.main(["--manifest", str(tmp_path / name), "record", "--only", "naive-*-tiny",
                            "--workers", str(workers)]) == 0  # fmt: skip
    assert (tmp_path / "one.json").read_bytes() == (tmp_path / "three.json").read_bytes()


def test_an_empty_selection_is_an_error(capsys: pytest.CaptureFixture) -> None:
    assert golden.main(["check", "--only", "no-such-case-*"]) == 1
    assert "no cases selected" in capsys.readouterr().err


def test_compare_with_head_runs_the_cases_in_a_worktree(capsys: pytest.CaptureFixture) -> None:
    args = ["compare", "--base", "HEAD", "--only", "naive-*-tiny", "--coverage", "naive/milk_run.py"]
    assert golden.main(args) == 0
    out = capsys.readouterr().out
    assert "2 SAME" in out and "naive/milk_run.py:" in out and "no selected case executes" in out
    assert (
        "golden-worktree"
        not in subprocess.run(  # the temporary worktree was removed
            ["git", "worktree", "list"], capture_output=True, text=True, cwd=REPO, check=True
        ).stdout
    )


def test_compare_exits_1_on_a_difference(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    changed = Result("naive-milk-run-tiny", "ff", 1, 0, 0)
    monkeypatch.setattr(golden, "run_at_ref", lambda *a, **k: [changed])
    assert golden.main(["compare", "--base", "HEAD", "--only", "naive-milk-run-tiny"]) == 1
    assert "DIFFERENT" in capsys.readouterr().out


def test_a_bad_ref_fails_loudly() -> None:
    with pytest.raises(subprocess.CalledProcessError):
        golden.run_at_ref("no-such-ref", [], "fast", 1, Path("/nonexistent"))


def test_a_failing_worktree_run_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(golden, "OVERLAY", ())  # no engine in the worktree, so `run` can't start
    monkeypatch.setattr(golden, "OVERLAY_GLOBS", ())
    with pytest.raises(RuntimeError, match="failed"):
        golden.run_at_ref("HEAD", [], "fast", 1, tmp_path)


def test_diff_prints_the_first_divergent_timestep(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    def fake_base(ref: str, only: list[str], tier: str, workers: int, out_dir: Path) -> list[Result]:
        text, _ = golden.select(load_cases(), only)[0].build()
        rows = text.splitlines()
        rows[5] = "5 0 move 0 0"  # plant a divergence at the base
        (out_dir / f"{only[0]}.txt").write_text("\n".join(rows) + "\n")
        return [Result(only[0], "aa", 1)]

    monkeypatch.setattr(golden, "run_at_ref", fake_base)
    assert golden.main(["diff", "naive-milk-run-tiny"]) == 1
    assert "first difference at timestep" in capsys.readouterr().out


def test_diff_with_nothing_changed_and_with_a_missing_case(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    assert golden.main(["diff", "naive-milk-run-tiny"]) == 0
    assert "identical" in capsys.readouterr().out
    assert golden.main(["diff", "no-such-case"]) == 1
    monkeypatch.setattr(golden, "run_at_ref", lambda *a, **k: [Result("naive-milk-run-tiny", error="gone")])
    assert golden.main(["diff", "naive-milk-run-tiny", "--base", "old"]) == 1
    assert "not buildable at old" in capsys.readouterr().err


def test_diff_when_the_case_cannot_be_built_in_the_working_tree(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(golden, "load_cases", lambda *a: [Case("x", broken, "fast", TINY)])
    monkeypatch.setattr(golden, "run_at_ref", lambda *a, **k: [Result("x", "aa", 1)])
    assert golden.main(["diff", "x"]) == 1
    assert "not buildable in the working tree" in capsys.readouterr().err


def test_the_module_runs_as_a_script(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "warehouse.golden", "--manifest", str(tmp_path / "m.json"), "record",
         "--only", "naive-milk-run-tiny"],
        cwd=REPO, capture_output=True, text=True, check=False, env={"PYTHONPATH": "src"},
    )  # fmt: skip
    assert done.returncode == 0, done.stderr


def test_line_ranges_are_collapsed() -> None:
    assert golden._ranges([3, 4, 5, 9, 11, 12]) == "3-5, 9, 11-12"
    assert golden._ranges([]) == ""


def test_a_referee_that_prints_nothing_is_a_problem(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "x.txt").write_text("0 0 move 1 1\n")
    monkeypatch.setattr(
        golden, "REPO", tmp_path
    )  # no vendor/ti-testbench/cli.mjs there: node prints an error
    problems = golden.referee_problems([case("x")], [Result("x", "aa", 1)], tmp_path)
    assert "printed no report" in problems[0]


def test_check_fails_when_the_referee_disagrees(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    manifest = tmp_path / "m.json"
    assert golden.main(["--manifest", str(manifest), "record", "--only", "naive-milk-run-tiny"]) == 0
    monkeypatch.setattr(golden, "referee_problems", lambda *a: ["naive-milk-run-tiny: made up"])
    assert (
        golden.main(["--manifest", str(manifest), "check", "--referee", "--only", "naive-milk-run-tiny"]) == 1
    )


def test_the_worktree_run_command_writes_results(tmp_path: Path) -> None:
    assert golden.main(["run", "--out", str(tmp_path / "o"), "--only", "naive-milk-run-tiny"]) == 0
    (row,) = json.loads((tmp_path / "o/results.json").read_text())
    assert row["name"] == "naive-milk-run-tiny" and (tmp_path / "o/naive-milk-run-tiny.txt").exists()


def test_coverage_of_a_selection_that_cannot_run_is_an_error() -> None:
    with pytest.raises(RuntimeError, match="coverage failed"):
        golden.uncovered_lines(Path("naive/milk_run.py"), ["no-such-case"], "fast")
