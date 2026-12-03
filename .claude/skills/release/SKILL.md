---
name: release
description: Use when preparing a release of imageserver-export - bumps the pyproject version, moves the CHANGELOG Unreleased section to the new version, runs make check and the docs build, then stops and hands the tag to a person (publishing to PyPI stays a human step).
---

# Prepare a release

Publishing is a human step: pushing a `vX.Y.Z` tag publishes to PyPI
(`.github/workflows/release.yml`, trusted publishing). Prepare everything up to
the tag, then stop, unless the person has asked you in this conversation to
release.

1. **Pick the version** from `CHANGELOG.md` `## [Unreleased]` (Semantic
   Versioning, 0.x): a removal or an incompatible change, or any `Added`,
   bumps the minor; only fixes bump the patch.

2. **Bump it**: `uv version X.Y.Z` (updates `pyproject.toml` and `uv.lock`).

3. **Move the changelog**: rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD`
   (today's date), and open a new empty `## [Unreleased]` only if there is
   something already waiting for the next one. Keep the issue links.

4. **Check**:

   ```bash
   make check
   uv run --group docs zensical build
   uv build
   ```

5. Commit `chore(release): X.Y.Z` on a branch, open the PR, and once it is
   merged, hand over: "to publish, tag the merge commit:
   `git tag vX.Y.Z <sha> && git push origin vX.Y.Z`". The release workflow
   checks the tag matches `pyproject.toml`, runs the tests, publishes to PyPI
   and creates the GitHub release.
