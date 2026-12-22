#!/usr/bin/env bash
# macOS still has Bash 3.2, which has neither mapfile nor ${name^^}.
mapfile -t files < <(find . -name '*.txt')
for file in "${files[@]}"; do
  echo "${file^^}"
done
