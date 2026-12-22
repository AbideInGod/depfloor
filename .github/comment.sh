#!/usr/bin/env bash
# Used by action.yml: write the comment of a pull request, or change the one that is there.
set -euo pipefail

file=$1
number=$DEPFLOOR_PULL
# Several projects or steps have a comment each.
key=$(printf '%s|%s' "$DEPFLOOR_PATH" "$DEPFLOOR_LANGUAGE" | sha256sum | cut -c 1-12)
mark="<!-- depfloor $key -->"
api="repos/$GITHUB_REPOSITORY/issues"

# Others may have the mark in a quote. The token of a workflow cannot ask who it belongs to, but
# then the comment is by a bot.
if me=$(gh api user --jq .login 2>/dev/null) && [[ $me =~ ^[A-Za-z0-9-]+$ ]]; then
  whose=".user.login == \"$me\""
else
  whose='.user.type == "Bot"'
fi
own=".[] | select($whose) | select(.body | startswith(\"$mark\")) | .id"
if ! known=$(gh api --paginate "$api/$number/comments" --jq "$own"); then
  echo "::warning::depfloor cannot read the comments of this pull request"
  exit 0
fi
known=$(head -n 1 <<<"$known")

if [ ! -s "$file" ]; then
  # Nothing is updated any more, so what an earlier version of the pull request broke is gone.
  if [ -z "$known" ]; then exit 0; fi
  printf '%s\n### depfloor: this no longer changes the version of a dependency\n' "$mark" > "$file"
else
  { printf '%s\n' "$mark"; tail -n +2 "$file"; } > "$file.new"
  mv "$file.new" "$file"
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
