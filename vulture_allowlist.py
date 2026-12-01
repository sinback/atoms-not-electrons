"""vulture allowlist: names that look unused from src/ and guardrails/ but aren't.

vulture deliberately doesn't scan tests/, so code that's referenced only by its own
tests still gets flagged. Every entry here must say who really uses it. vulture
parses this file; nothing imports it.
"""

from guardrails.manifest import find_mismatches
from warehouse.sim.actions import format_solution
from warehouse.sim.world import World

find_mismatches  # pins check: tests/test_protected_files.py (run in CI)

# guardrails/pretooluse.py configures a shlex.shlex lexer; the shlex module reads these.
_.whitespace
_.whitespace_split
_.commenters

# Simulator API for the solvers (milestones 5 and 6); exercised in tests/test_sim_*.py.
format_solution  # solvers write their submission file with it
World.copy  # solvers' lookahead: try actions on a copy, keep the real state untouched
