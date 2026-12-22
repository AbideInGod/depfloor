#!/usr/bin/env bash
# Used by action.yml: write the comment of a pull request, or change the one that is there.
set -euo pipefail

file=$1
number=$DEPFLOOR_PULL
mark='<!-- depfloor -->'
api="repos/$GITHUB_REPOSITORY/issues"

# Only a comment by the same account can be changed. Others may have the mark in a quote.
own='.[] | select(.user.type == "Bot") | select(.body | startswith("'"$mark"'")) | .id'
if ! known=$(gh api --paginate "$api/$number/comments" --jq "$own"); then
  echo "::warning::depfloor cannot read the comments of this pull request"
  exit 0
fi
known=$(head -n 1 <<<"$known")

if [ ! -s "$file" ]; then
  # Nothing is updated any more, so what an earlier version of the pull request broke is gone.
  if [ -z "$known" ]; then exit 0; fi
  printf '%s\n### depfloor: this no longer changes the version of a dependency\n' "$mark" > "$file"
fi
if [ -n "$known" ]; then
  request=(--method PATCH "$api/comments/$known")
else
  request=(--method POST "$api/$number/comments")
fi
# Pull requests from forks may only read, and the results are in the summary anyway.
if ! gh api "${request[@]}" --field "body=@$file" --silent; then
  echo "::warning::depfloor may not write a comment; it needs the permission \"pull-requests: write\", which pull requests from forks never have"
fi
