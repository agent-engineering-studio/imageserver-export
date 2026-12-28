#!/usr/bin/env bash
# The live contract failed: say it on ONE issue (label `live-contract`),
# opened the first time and commented on after that. Facts only, taken from
# the pytest output: no model reads it, so no API key is needed.
# Usage: live-triage.sh <dir with live.log and live-record.diff>
set -euo pipefail
dir=$1
log=$dir/live.log
run="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
body=$(mktemp)

counts=$(grep -E '^=+ .*(failed|passed|error).* in [0-9.]+s' "$log" | tail -n 1 | tr -d '=' | xargs || true)
failed=$(grep -oE '^(FAILED|ERROR) [^ ]+' "$log" | sort -u || true)
answers=$(grep -oE "<title>[45][0-9]{2} [A-Za-z ]+|error '[45][0-9]{2} [A-Za-z ]+|httpx\.[A-Za-z]*Timeout|httpx\.ConnectError" "$log" \
  | sed -E "s/^(<title>|error ')//" | sort -u || true)

{
  echo "The live contract test failed: $run"
  echo
  echo "**Result:** ${counts:-pytest did not reach its summary}"
  echo
  if [ -n "$answers" ]; then
    echo "**The server answered with an error.** It may be down or refusing requests; a 404 can also be a renamed layer:"
  else
    echo "**No HTTP error in the output.** The contract may have changed, or the test itself broke: read the log."
  fi
  echo
  echo '```text'
  echo "${answers:-none}"
  echo '```'
  echo
  echo "**Tests:**"
  echo
  echo '```text'
  echo "${failed:-none listed}"
  echo '```'
  echo
  echo "<details><summary>Changes from the recorded descriptions (first 100 lines)</summary>"
  echo
  echo '````diff'
  head -n 100 "$dir/live-record.diff" 2>/dev/null | cut -c1-300 || true
  echo '````'
  echo
  echo "</details>"
  echo
  echo "The full output is in the \`live\` artifact of the run. This issue closes by itself when the weekly test passes."
} > "$body"

gh label create live-contract --color D93F0B --force \
  --description "The weekly live test against the EEA server"
issue=$(gh issue list --label live-contract --state open --json number -q '.[0].number // empty')
if [ -n "$issue" ]; then
  gh issue comment "$issue" --body-file "$body"
else
  gh issue create --label live-contract --body-file "$body" \
    --title "Live contract test failing against the EEA server"
fi
