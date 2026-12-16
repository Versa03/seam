# Seam live demo pull requests

Seam runs its own two-workflow GitHub Action on this repository against the synthetic
functions in `demo/sample_pkg/textkit.py`, using `seam.toml` (`fail_on_divergence = true`).

`demo/setup_demo.py` creates or resets three pull request branches off `main`:

- `demo/divergence-camelize` (`refactor: replace regex in camelize with split`): passes all unit tests while diverging on `camelize('_')` (`'_'` vs `''`).
- `demo/clean-ordinal` (`refactor: clarify ordinal suffix lookup`): behavior-preserving refactor (`NO DIVERGENCE FOUND`).
- `demo/impure-register-rule` (`refactor: log irregular rule registrations`): adds `logging` (`UNVERIFIABLE`: `io_static`).

## Local verification

```powershell
python demo/setup_demo.py --local-only --dest ../seam-demo-local
```

Add `--followup` to include the second commit on `demo/clean-ordinal` (`ordinalize`).

## GitHub pull requests

```powershell
python demo/setup_demo.py --push --repo Versa03/seam
```

Add `--only-followup` after the pull requests exist to push the second commit on
`demo/clean-ordinal` and update its sticky receipt comment in place. Add `--reset-prs`
to close existing open demo pull requests before creating new ones.

The script requires `git` and `gh` on `PATH`. It never stores or prints tokens.
