## Summary

Describe the change and the problem it solves.

## Safety and verification

- [ ] Safety invariants remain enforced outside prompts (tool schema, safety governor and simulator checks).
- [ ] Tests cover success, refusal/error paths and trace/checkpoint impact where applicable.
- [ ] `python -m ruff check rescuemind tests`, `python -m ruff format --check rescuemind tests`, `python -m mypy rescuemind` and `python -m pytest -q` pass locally.
- [ ] Docs and benchmark claims are updated and factual.

## Evidence

Paste relevant test output, trace verification output or before/after benchmark metrics.
