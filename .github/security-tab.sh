#!/usr/bin/env bash
# Used by action.yml: send results to the Security tab of the repository.
set -euo pipefail

file=$1
commit=$GITHUB_SHA
# GitHub would take what is not in there for solved.
if grep -q '"executionSuccessful": false' "$file"; then
  echo "::notice::depfloor could not check everything, so the Security tab stays as it was"
  exit 0
fi
packed=$(mktemp)
gzip -c "$file" | base64 | tr -d '\n' > "$packed"
if ! gh api --method POST "repos/$GITHUB_REPOSITORY/code-scanning/sarifs" --silent \
  --raw-field "commit_sha=$commit" --raw-field "ref=$GITHUB_REF" \
  --raw-field "tool_name=depfloor" --field "sarif=@$packed"; then
  echo "::warning::depfloor may not write to the Security tab; it needs the permission \"security-events: write\", and in private repositories GitHub Code Security"
fi
