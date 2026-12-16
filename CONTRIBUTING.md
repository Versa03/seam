# Contributing to Seam

Thank you for your interest in contributing to Seam (`seam-diff`).

## Development setup

Seam supports Python 3.11+ on Linux and Windows.

```bash
uv venv
uv pip install -e ".[dev]"
pytest
```

## Guidelines

- Keep runtime dependencies minimal (`hypothesis` and `coverage` only).
- Ensure changes work on both Linux and Windows (no POSIX-only APIs without a Windows fallback).
- Preserve deterministic receipt output: same base, head, seed, config, and cache must produce identical `receipt.json` apart from `started_at` and `elapsed_s`.
- Avoid overclaiming language in code, templates, and docs: `tests/test_wording.py` enforces this rule.
- Add unit tests for every bug fix or behavior change.

## Pull requests

1. Fork the repository and create a feature branch from `main`.
2. Run `pytest` and confirm all tests pass.
3. Open a pull request with a clear description of the change and how it was tested.
