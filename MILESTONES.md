## Milestones for completing this project

0. ✅ Add rules to protect PROJECT_INSTRUCTIONS.md and worklists/BIG_ORDER.txt from modification (so that agents can't accidentally mess them up). git doesn't track file writeability permissions, so we'll need a GitHub Action to ensure that if these files are modified, PRs can't be merged. If we can disable the Write MCP call on the files or get agents to run `chmod -w` on them in their sandbox, that would be good too.
   - Done in five layers (see README, "Guardrails"). One step remains for the user: enable the GitHub ruleset that makes the `protected-files` check required.
1. ✅ Write a parser for order worklists, and tests for that parser.
   - Two-phase parser with located, typed errors in `src/warehouse/`. Tests cover the real input against the spec, every invalid fixture, every error path, and property-based round trips and single-fault mutations.
2. Do the rest of the assignment. (Note, we will replace this milestone with more well-defined ones soon)
