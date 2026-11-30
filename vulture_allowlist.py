"""vulture allowlist: names that look unused from src/ and guardrails/ but aren't.

vulture deliberately doesn't scan tests/, so code that's referenced only by its own
tests still gets flagged. Every entry here must say who really uses it. vulture
parses this file; nothing imports it.
"""

from guardrails.manifest import find_mismatches
from warehouse.model import Order

find_mismatches  # pins check: tests/test_protected_files.py (run in CI)
Order.demand  # public API for the upcoming simulator/solver; exercised in tests/test_parser.py

# guardrails/pretooluse.py configures a shlex.shlex lexer; the shlex module reads these.
_.whitespace
_.whitespace_split
_.commenters
