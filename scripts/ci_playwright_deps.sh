#!/usr/bin/env bash
# Install Playwright's headless Chromium and the OS libraries it needs, cache-first (spec 523).
#
# The browser lands in Playwright's own cache directory and the .deb archives in $APT_ARCHIVES; CI restores both
# before this runs, keyed on the Playwright version. On a warm cache nothing is fetched from an apt mirror. On a cold
# cache, or when the cached archives no longer match the runner image, it updates the indexes and downloads once.
# Any failure is fatal: a missing library must fail loudly, never leave a skipped browser test behind.
set -euo pipefail

archives="${APT_ARCHIVES:-$HOME/.cache/apt-archives}"
mkdir -p "$archives/partial"

uv run playwright install --only-shell chromium

# Playwright's own list of the packages missing on this host, one per indented line.
# The dry run exits non-zero exactly when packages are missing, so its status is read from the report instead.
status=0
missing_report="$(uv run playwright install-deps --dry-run chromium 2>&1)" || status=$?
if [ "$status" -ne 0 ] && ! grep -q '^Missing system dependencies' <<<"$missing_report"; then
  printf '%s\n' "$missing_report" >&2
  exit "$status"
fi
mapfile -t packages < <(printf '%s\n' "$missing_report" | awk '/^  [a-z0-9][a-z0-9.+-]*$/ {print $1}')

if [ "${#packages[@]}" -eq 0 ]; then
  echo "No missing system dependencies."
  exit 0
fi

apt_install=(sudo apt-get -o "Dir::Cache::archives=$archives" install -y --no-install-recommends)
if "${apt_install[@]}" --no-download "${packages[@]}"; then
  echo "Installed ${#packages[@]} packages from the cached archives."
else
  echo "Cached archives do not cover ${packages[*]}; downloading."
  sudo apt-get update
  "${apt_install[@]}" "${packages[@]}"
fi

# apt runs as root and leaves root-owned `lock` and `partial` entries behind; hand the directory back to the runner
# user so actions/cache can read and save it, or the cache is never written and every run pays the mirror again.
sudo chown -R "$(id -u):$(id -g)" "$archives"
rm -f "$archives/lock"
