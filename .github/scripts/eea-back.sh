#!/usr/bin/env bash
# The EEA server answers again: say it once on every open issue waiting for
# it (label `waits-for-eea`), then take the label off so it is said once.
# Running the scripts the issues need stays a person's decision.
set -euo pipefail
run="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
for n in $(gh issue list --label waits-for-eea --state open --json number -q '.[].number'); do
  gh issue comment "$n" --body "The EEA ImageServer answers again ($run).

The live scripts can run now:

- \`uv run python tests/live/repeat_window.py --runs 10 --json report.json\` (#5)
- \`uv run python tests/live/record_layers.py\` (#3), then review \`tests/live/recorded/catalog_draft.json\`"
  gh issue edit "$n" --remove-label waits-for-eea
done
