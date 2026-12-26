#!/usr/bin/env bash
# CLI in a shell script: gate a deploy on a human, fail closed on timeout.
#
#   cp .env.example .env.local    # fill TELEGRAM_BOT_TOKEN + HITL_ALLOWED_USERS
#   ./examples/cli_shell.sh staging
#
# Exit codes: 0 approved, 3 denied, 4 timed out, 5 cancelled, 2 config error.
set -euo pipefail

ENV="${1:-staging}"
TIMEOUT="${HITL_EXAMPLE_TIMEOUT:-10m}"

echo "About to deploy to ${ENV}."

set +e
hitl ask "Deploy $(git rev-parse --short HEAD 2>/dev/null || echo local) to ${ENV}?" \
  --option approve="Approve deploy" \
  --option deny="Reject" \
  --timeout "${TIMEOUT}" \
  --source "deploy-script" \
  --context examples/deploy-context.json \
  --json
CODE=$?
set -e

case "$CODE" in
  0)
    echo "approved -> deploying"
    # ./deploy.sh "${ENV}"
    ;;
  3)
    echo "denied by a human -> stopping" >&2
    exit 3
    ;;
  4)
    echo "no answer in ${TIMEOUT} -> refused (deny on timeout)" >&2
    exit 4
    ;;
  *)
    echo "could not ask (exit ${CODE})" >&2
    exit "$CODE"
    ;;
esac
