#!/usr/bin/env bash
# Tell a maintainer the report watch needs them: comment on the open
# `report-watch` issue, or open one. GitHub emails the @mention and assignment.
# Usage: alert.sh BODY_FILE   (needs GH_TOKEN, GH_REPO and NOTIFY in the environment)
set -euo pipefail

body_file=$1
label=report-watch

message=$(mktemp)
{
  echo "@$NOTIFY the weekly report watch needs a hand."
  echo
  cat "$body_file"
} > "$message"

if ! gh label list --search "$label" --json name --jq '.[].name' | grep -qx "$label"; then
  gh label create "$label" --color d93f0b --description "The weekly report watch needs a human"
fi

issue=$(gh issue list --label "$label" --state open --json number --jq '.[0].number // empty')
if [ -n "$issue" ]; then
  gh issue comment "$issue" --body-file "$message"
else
  gh issue create --title "Report watch needs attention" --label "$label" \
    --assignee "$NOTIFY" --body-file "$message"
fi
