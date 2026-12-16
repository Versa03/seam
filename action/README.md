# Seam Action

Two GitHub Actions workflows that post a behavior receipt on refactor pull requests.

## Files

- `seam-check.yml`: Workflow A. Runs on `pull_request`, checks out the PR, runs `seam check` between `base.sha` and `head.sha`, and uploads the receipt artifact `seam-receipt`.
- `seam-publish.yml`: Workflow B. Runs after Workflow A through `workflow_run`, downloads the artifact, validates it, and posts a sticky comment and a check run.

## Install

1. Copy `seam-check.yml` and `seam-publish.yml` into `.github/workflows/` in the target repository.
2. Add a `seam.toml` at the repository root when the repository needs custom settings.
3. Optional repository variables:
   - `SEAM_INSTALL_SPEC`: pip install spec for seam-diff. Default `git+https://github.com/Versa03/review-receipts.git`.
   - `SEAM_WHEEL_RELEASE`: release tag with a seam-diff wheel. When set, Workflow A and Workflow B download the wheel with `gh release download`.
   - `SEAM_WHEEL_REPO`: repository that holds the release. Default is the current repository.
4. Optional secret `FIREWORKS_API_KEY`: enables strategy synthesis for unannotated parameters. Fork pull requests receive an empty value and fall back to annotations and the strategy cache.

## Triggers and configuration

Workflow A runs `seam check` when any of these hold:

- The pull request has the label `refactor` (case-insensitive).
- The pull request title starts with `refactor:` or `chore(refactor)` (case-insensitive).
- `always = true` appears in `seam.toml` on the base commit.

Other pull requests exit through the fast gate before dependency installation and upload no artifact.

Workflow B reads `fail_on_divergence` from `seam.toml` on the default branch only. With `fail_on_divergence = true`, a divergence gives the check run a `failure` conclusion. Otherwise a divergence gives a `neutral` conclusion.

## Security model

- Workflow A has `contents: read` only. It never receives write tokens. It passes pull request titles and labels to shell steps through `env:` variables, never through direct expression interpolation, so pull request text cannot inject script commands.
- Workflow B has write permissions for pull requests and checks. It never checks out or runs pull request code. It installs only seam-diff.
- Workflow B downloads the `seam-receipt` artifact through the GitHub API, confirms that the pull request head SHA from the API equals `workflow_run.head_sha`, and confirms that `meta.json` matches the run before posting.
- Workflow B reads `fail_on_divergence` from the default branch checkout only.
- The publisher validates `receipt.json` strictly against the `seam/v1` schema before rendering or posting.
- Artifacts expire after 7 days.

## Receipt artifact

The artifact holds:

- `receipt.json`: the machine readable receipt.
- `receipt.md`: the rendered Markdown comment body.
- `meta.json`: `pr_number`, `base_sha`, `head_sha`, and `repo`.

Workflow A treats exit codes 0 and 1 from `seam check` as valid runs and fails the job on exit code 2 or a missing `receipt.json`.
