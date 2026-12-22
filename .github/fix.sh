#!/usr/bin/env bash
# Used by action.yml: raise lower bounds, and open a pull request with the result.
set -euo pipefail

branch=depfloor/raise-lower-bounds
options=("--language=$DEPFLOOR_LANGUAGE" --fix)
if [ "$DEPFLOOR_ALL" = true ]; then options+=(--all); fi

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "There are other changes already; run this right after actions/checkout." >&2
  exit 2
fi

# 1 only means that problems are left, such as an API that a newer release removed.
status=0
uvx --no-config --python ">=3.12" --from "$DEPFLOOR_SOURCE" \
  depfloor "${options[@]}" -- "$DEPFLOOR_PATH" || status=$?
if [ "$status" -gt 1 ]; then exit "$status"; fi

if git diff --quiet; then
  echo "No lower bound needs to be raised."
  exit 0
fi

base=$(git rev-parse --abbrev-ref HEAD)
if [ "$base" = HEAD ]; then
  echo "Run this on a branch, not on a pull request or a tag." >&2
  exit 2
fi
git switch --quiet --force-create "$branch"
git -c user.name="github-actions[bot]" \
  -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  commit --quiet --all --message "Raise lower bounds that are too low"
# The branch belongs to this action, so replace what an earlier run left there.
git push --quiet --force origin "HEAD:refs/heads/$branch"

if [ -n "$(gh pr list --head "$branch" --base "$base" --state open --json number --jq '.[].number')" ]; then
  echo "Updated the open pull request."
else
  gh pr create --head "$branch" --base "$base" --title "Raise lower bounds that are too low" --body \
"The code uses APIs that the oldest allowed versions of these dependencies do not have. This raises the lower bounds to the first releases that have them.

Please check that the project can require these versions, and update the lock file if there is one. Found by [depfloor](https://github.com/AbideInGod/depfloor)."
fi
