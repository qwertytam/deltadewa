## Summary

<!-- What changed and why. Link the issue: "Closes #NNN". -->

## Field test

<!--
Steps a person runs on real data, which the tests cannot. A checklist: setup
first (on a scratch copy, never the live files), then one `- [ ]` step per
check, each saying what a pass looks like. It lives here, never in `docs/`.
Record results privately, in words, never a figure from the book (SECURITY.md);
this PR carries the steps and no results.

Or, if there is nothing to try by hand: "no field test: <why>".
-->

## Checklist

- [ ] Gate is green: `pytest`, `mypy deltadewa`, `ruff check .`, `ruff format --check .`, `pylint deltadewa`
- [ ] `CHANGELOG.md` has an entry under `## [Unreleased]`, **or** this PR says "no changelog entry: <why>" (pure refactor, tests-only, docs-only). See `docs/RELEASING.md`
- [ ] No version bump unless this is a release PR (`docs/RELEASING.md`)
- [ ] No real operational values in the diff (`SECURITY.md`)
- [ ] A `## Field test` section above, **or** "no field test: <why>". Not in `docs/` (`CLAUDE.md` "Workflow expectations")
