# Security Policy

## Threat model

Seam analyzes untrusted pull request code in CI and optionally accepts strategy expressions from a language model reading untrusted source code.

Key boundaries:

1. **Two-workflow CI isolation**: Untrusted PR code runs only in a read-only `pull_request` workflow (`contents: read`). Comment and check-run publishing runs in a separate `workflow_run` workflow that never checks out or executes PR code and strictly validates `receipt.json` before rendering.
2. **Strategy expression validation**: Model-written and user-configured Hypothesis strategy expressions pass through an AST validator, AST rewrite transform, and runtime size/step/memory budgets in `seam_diff/strategy.py`.
3. **Worker isolation**: Target functions run in dedicated subprocesses with `FIREWORKS_API_KEY` stripped from the environment and a `sys.addaudithook` guard for accidental IO. Note that `sys.addaudithook` is a purity detector, not a security sandbox; OS/runner isolation comes from the CI runner.

## Reporting a vulnerability

Please do not open a public issue for security vulnerabilities. Report security issues privately via GitHub Security Advisories on this repository.
