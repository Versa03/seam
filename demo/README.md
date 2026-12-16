# Seam demo repository

The demo uses `inflection` pinned at commit
`1d1699df2a988bc3038326d1663ee2510df33a69` from
`https://github.com/jpvanhal/inflection.git`.

`demo/setup_demo.py` builds a repository with `seam.toml` (`fail_on_divergence = true`),
the two Seam workflows, and three pull request branches:

- `demo/divergence-parameterize` (`refactor: simplify parameterize regex handling`)
- `demo/clean-ordinal` (`refactor: clarify ordinal suffix lookup`)
- `demo/impure-irregular` (`refactor: log irregular inflection registrations`)

## Local repository

```powershell
python demo/setup_demo.py --local-only --dest ../seam-demo --source-repo ../inflection
```

Add `--followup` to add the second commit on `demo/clean-ordinal` that refactors `ordinalize`.

## GitHub repository

Create an empty repository `OWNER/NAME` on GitHub, then run:

```powershell
python demo/setup_demo.py --push --repo OWNER/NAME
```

The script force-pushes `main` and the three branches, ensures the `refactor` label exists,
and opens or updates the three pull requests with that label.

Add `--followup` after the pull requests exist to push the second commit on
`demo/clean-ordinal` and update the sticky receipt comment in place. Add `--reset-prs`
to close existing open demo pull requests before creating new ones.

The script needs `git` and `gh` on `PATH`. It never stores or prints tokens.
