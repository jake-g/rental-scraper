#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${SCRIPT_DIR}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="${SCRIPT_DIR}/../.venv/bin/python"
fi
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="python3"
fi

PUSH=false
PROFILE=""
for arg in "$@"; do
  case "${arg}" in
    --push) PUSH=true ;;
    --profile=*) PROFILE="${arg#*=}" ;;
  esac
done

EXTRA_ARGS=()
if [[ -n "${PROFILE}" ]]; then
  EXTRA_ARGS+=(--profile "${PROFILE}")
fi

"${PYTHON_BIN}" "${SCRIPT_DIR}/run_daily.py" \
  "${EXTRA_ARGS[@]}" \
  --delay 1.5 \
  --update-tracker

if [[ "${PUSH}" == "true" ]]; then
  cd "${SCRIPT_DIR}"
  git add REPORT.md data/dashboard.json data/shortlist.json data/shortlist.md \
    data/seen_listings.json data/run_history.jsonl data/plots/
  if ! git diff --cached --quiet; then
    git commit -m "Refresh rental scrape data and report"
    git pull --rebase origin main
    git push origin main
  fi
fi
