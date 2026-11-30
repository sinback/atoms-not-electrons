"""Guardrails that keep agents (and humans) from modifying protected repo files.

Stdlib-only on purpose: these modules run as Claude Code hooks and in CI
before any project dependencies are installed.

Layers (see README "Guardrails" for the full picture):
  - pretooluse: Claude Code PreToolUse hook that refuses writes to protected files
  - lock:       Claude Code SessionStart hook that makes protected files immutable
  - pr_check:   PR status check (pull_request_target) that fails PRs touching them
  - manifest:   the shared parser for .github/protected-files.sha256
"""
