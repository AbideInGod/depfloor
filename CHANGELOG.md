# Changelog

## 0.1.0 (2026-12-21)

First release.

- Reports symbols and keyword arguments that are missing at the oldest or the newest
  release allowed by each declared dependency range.
- Finds the release that added or removed each symbol and suggests a lower bound.
- Text, JSON and GitHub annotation output, and a pre-commit hook.
