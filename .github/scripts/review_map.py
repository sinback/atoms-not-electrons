"""Sort a pull request's changed files into review tiers, as one comment for the PR.

Reads .github/review-map.toml (see the comments in that file for the tiers) and a list of
changed file paths, one per line on stdin, and prints the comment as Markdown. The review-map
workflow posts it; the first line is a marker so the workflow can find and update its own
comment instead of adding a new one on every push.

    git diff --name-only origin/main...HEAD \
        | python3 .github/scripts/review_map.py --repo OWNER/REPO --sha SHA
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MAP = REPO_ROOT / ".github" / "review-map.toml"

# The workflow searches for this to find its earlier comment.
MARKER = "<!-- review-map -->"

TIERS = ("generated", "verify-via", "read-closely")


@dataclass(frozen=True)
class Rule:
    tier: str
    paths: tuple[str, ...]
    why: str
    artifact: str | None = None


def glob_to_regex(glob: str) -> re.Pattern[str]:
    """Translate `*` (one path segment) and `**` (any depth) into a regular expression."""
    out = []
    i = 0
    while i < len(glob):
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out))


def load_rules(map_path: Path = DEFAULT_MAP) -> tuple[Rule, ...]:
    """Read and validate the map. A typo in a tier name should fail loudly, not quietly skip."""
    raw = tomllib.loads(map_path.read_text(encoding="utf-8"))
    rules = []
    for entry in raw.get("rule", []):
        tier = entry["tier"]
        if tier not in TIERS:
            raise ValueError(f"{map_path}: unknown tier {tier!r}; expected one of {TIERS}")
        if tier == "verify-via" and "artifact" not in entry:
            raise ValueError(f"{map_path}: a verify-via rule needs an `artifact`")
        rules.append(Rule(tier, tuple(entry["paths"]), entry["why"], entry.get("artifact")))
    return tuple(rules)


def classify(path: str, rules: tuple[Rule, ...]) -> Rule | None:
    """The rule for `path`, or None if it is reviewed as usual.

    Several rules may match one file as long as they agree on the tier (and, for verify-via,
    on the artifact); the first one's explanation is used. Rules that disagree are a mistake in
    the map, so that raises instead of silently picking one.
    """
    matches = [r for r in rules if any(glob_to_regex(g).fullmatch(path) for g in r.paths)]
    if not matches:
        return None
    first = matches[0]
    for other in matches[1:]:
        if (other.tier, other.artifact) != (first.tier, first.artifact):
            raise ValueError(
                f"{path} matches conflicting rules: "
                f"{first.tier} ({first.artifact}) and {other.tier} ({other.artifact})"
            )
    return first


def render(files: list[str], rules: tuple[Rule, ...], blob_base: str | None = None) -> str:
    """The comment body. `blob_base` (like https://github.com/o/r/blob/<sha>) makes artifact links."""
    by_rule: dict[int, list[str]] = {i: [] for i in range(len(rules))}
    other: list[str] = []
    for path in sorted(set(files)):
        rule = classify(path, rules)
        if rule is None:
            other.append(path)
        else:
            by_rule[rules.index(rule)].append(path)

    def tier_files(tier: str) -> list[tuple[Rule, list[str]]]:
        return [(r, by_rule[i]) for i, r in enumerate(rules) if r.tier == tier and by_rule[i]]

    intro = "Which of this PR's files to read, and which to check another way."
    lines = [MARKER, "## Review map", "", intro, ""]

    read = tier_files("read-closely")
    if read:
        lines += ["### Read these closely", ""]
        for rule, paths in read:
            lines += [f"- `{p}`" for p in paths] + [f"  - {rule.why}"]
        lines.append("")

    via = tier_files("verify-via")
    if via:
        lines += ["### Check through an artifact instead of reading the code", ""]
        for rule, paths in via:
            assert rule.artifact is not None  # load_rules guarantees it for this tier
            link = f"[`{rule.artifact}`]({blob_base}/{rule.artifact})" if blob_base else f"`{rule.artifact}`"
            lines += [f"- `{p}` → check {link}" for p in paths] + [f"  - {rule.why}"]
        lines.append("")

    skipped = tier_files("generated")
    if skipped:
        count = sum(len(paths) for _, paths in skipped)
        lines += [f"### Skip: {count} generated file{'s' if count != 1 else ''}", ""]
        for rule, paths in skipped:
            lines += [f"{rule.why}", "", "<details><summary>Files</summary>", ""]
            lines += [f"- `{p}`" for p in paths] + ["", "</details>"]
        lines.append("")

    if other:
        lines += [f"### Everything else ({len(other)}): review as usual", ""]
        lines += [f"- `{p}`" for p in other]
        lines.append("")

    if not (read or via or skipped or other):
        lines += ["No changed files.", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None, stdin: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--map", type=Path, default=DEFAULT_MAP)
    parser.add_argument("--repo", help="OWNER/REPO, for artifact links")
    parser.add_argument("--sha", help="commit to link artifacts at")
    args = parser.parse_args(argv)
    lines = stdin if stdin is not None else sys.stdin.read().splitlines()
    files = [line.strip() for line in lines if line.strip()]
    blob_base = f"https://github.com/{args.repo}/blob/{args.sha}" if args.repo and args.sha else None
    print(render(files, load_rules(args.map), blob_base))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
