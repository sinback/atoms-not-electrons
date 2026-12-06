"""Tests for .github/scripts/review_map.py and the real .github/review-map.toml.

Two kinds of test live here. The first group feeds the classifier small, made-up maps, so
each behaviour is checked in isolation. The second group checks the *real* map against the
repository, so it can't quietly go stale when files are renamed.
"""

from pathlib import Path

import pytest
import review_map
from review_map import Rule, classify, glob_to_regex, load_rules, render

REPO = Path(__file__).resolve().parents[2]

RULES = (
    Rule("generated", ("gen/**",), "made by a script"),
    Rule("verify-via", ("tests/test_a.py",), "look at the pictures", artifact="gen/README.md"),
    Rule("read-closely", ("tests/test_b.py",), "teaches"),
)


class TestGlobs:
    @pytest.mark.parametrize(
        ("glob", "path", "expected"),
        [
            ("docs/rules/**", "docs/rules/img/x.svg", True),  # ** crosses directories
            ("docs/rules/**", "docs/other/x.svg", False),
            ("tests/*.py", "tests/test_a.py", True),
            ("tests/*.py", "tests/sub/test_a.py", False),  # * stays inside one directory
            ("a.b", "aXb", False),  # a dot is a dot, not "any character"
        ],
    )
    def test_matching(self, glob: str, path: str, expected: bool) -> None:
        assert bool(glob_to_regex(glob).fullmatch(path)) is expected


class TestClassify:
    def test_rules_that_agree_may_overlap(self) -> None:
        rules = (
            Rule("read-closely", ("tests/*.py",), "first"),
            Rule("read-closely", ("tests/test_a.py",), "second"),
        )
        rule = classify("tests/test_a.py", rules)
        assert rule is not None
        assert rule.why == "first"  # the first match supplies the explanation

    def test_verify_via_rules_with_the_same_artifact_agree(self) -> None:
        rules = (
            Rule("verify-via", ("a/**",), "x", artifact="pics.md"),
            Rule("verify-via", ("a/b.py",), "y", artifact="pics.md"),
        )
        assert classify("a/b.py", rules) is not None

    def test_rules_with_different_tiers_conflict(self) -> None:
        rules = (*RULES, Rule("read-closely", ("tests/*.py",), "teaches"))  # also matches test_a.py
        with pytest.raises(ValueError, match=r"tests/test_a\.py matches conflicting rules"):
            classify("tests/test_a.py", rules)

    def test_verify_via_rules_with_different_artifacts_conflict(self) -> None:
        rules = (
            Rule("verify-via", ("a/**",), "x", artifact="one.md"),
            Rule("verify-via", ("a/b.py",), "y", artifact="two.md"),
        )
        with pytest.raises(ValueError, match="conflicting rules"):
            classify("a/b.py", rules)

    def test_unmatched_file_is_reviewed_as_usual(self) -> None:
        assert classify("src/warehouse/cli.py", RULES) is None


class TestRender:
    def test_each_file_lands_in_its_tier(self) -> None:
        text = render(["gen/a.svg", "tests/test_a.py", "tests/test_b.py", "src/x.py"], RULES)
        assert text.startswith(review_map.MARKER)
        assert "### Skip: 1 generated file\n" in text
        assert "- `tests/test_a.py` → check `gen/README.md`" in text
        assert "### Read these closely\n\n- `tests/test_b.py`" in text
        assert "### Everything else (1): review as usual\n\n- `src/x.py`" in text

    def test_artifact_becomes_a_link_when_given_a_base_url(self) -> None:
        text = render(["tests/test_a.py"], RULES, blob_base="https://github.com/o/r/blob/abc")
        assert "[`gen/README.md`](https://github.com/o/r/blob/abc/gen/README.md)" in text

    def test_empty_tiers_are_left_out(self) -> None:
        text = render(["src/x.py"], RULES)
        assert "Read these closely" not in text
        assert "Skip" not in text

    def test_no_files(self) -> None:
        assert "No changed files." in render([], RULES)

    def test_duplicates_are_listed_once(self) -> None:
        assert render(["src/x.py", "src/x.py"], RULES).count("- `src/x.py`") == 1


class TestLoadRules:
    def write(self, tmp_path: Path, body: str) -> Path:
        path = tmp_path / "map.toml"
        path.write_text(body, encoding="utf-8")
        return path

    def test_unknown_tier_is_an_error(self, tmp_path: Path) -> None:
        path = self.write(tmp_path, '[[rule]]\ntier = "skim"\npaths = ["a"]\nwhy = "x"\n')
        with pytest.raises(ValueError, match="unknown tier 'skim'"):
            load_rules(path)

    def test_verify_via_needs_an_artifact(self, tmp_path: Path) -> None:
        path = self.write(tmp_path, '[[rule]]\ntier = "verify-via"\npaths = ["a"]\nwhy = "x"\n')
        with pytest.raises(ValueError, match="needs an `artifact`"):
            load_rules(path)


def test_main_reads_stdin_and_prints(capsys: pytest.CaptureFixture[str]) -> None:
    assert review_map.main(["--repo", "o/r", "--sha", "abc"], stdin=["tests/test_sim_rules.py", ""]) == 0
    out = capsys.readouterr().out
    assert "https://github.com/o/r/blob/abc/docs/rules/README.md" in out


class TestRealMap:
    """The checked-in map against the checked-in repository."""

    def test_every_rule_matches_something(self) -> None:
        tracked = [str(p.relative_to(REPO)) for p in REPO.rglob("*") if p.is_file() and ".git/" not in str(p)]
        for rule in load_rules():
            for glob in rule.paths:
                pattern = glob_to_regex(glob)
                assert any(pattern.fullmatch(f) for f in tracked), f"{glob} matches no file; stale map?"

    def test_no_tracked_file_matches_conflicting_rules(self) -> None:
        rules = load_rules()
        for path in REPO.rglob("*"):
            if path.is_file() and ".git/" not in str(path):
                classify(str(path.relative_to(REPO)), rules)  # raises on a conflict

    def test_every_artifact_exists(self) -> None:
        for rule in load_rules():
            if rule.artifact:
                assert (REPO / rule.artifact).is_file(), f"{rule.artifact} is missing"

    def test_generated_globs_are_collapsed_in_gitattributes(self) -> None:
        # The map says "skip it"; .gitattributes is what makes GitHub fold its diff.
        attributes = (REPO / ".gitattributes").read_text(encoding="utf-8")
        for rule in load_rules():
            if rule.tier == "generated":
                for glob in rule.paths:
                    assert f"{glob} linguist-generated=true" in attributes
