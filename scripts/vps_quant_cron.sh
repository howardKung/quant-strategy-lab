#!/usr/bin/env bash
# Antigravity Division 4: Independent Contabo VPS Punctual Polling Dispatcher
# Strictly isolated from Division 2/3 alpha_cron.sh!
#
# Usage on Contabo VPS (zero-delay replacement for GitHub Actions free-tier cron):
#   1. Ensure your GitHub Fine-Grained PAT in ~/.quant_cron.env (chmod 600) has
#      "Actions: Read and write" on howardKung/quant-strategy-lab:
#        printf 'GH_PAT=%s\n' 'github_pat_xxx' > ~/.quant_cron.env && chmod 600 ~/.quant_cron.env
#   2. Install script:
#        mkdir -p ~/quant-cron && curl -fsSL https://raw.githubusercontent.com/howardKung/quant-strategy-lab/main/scripts/vps_quant_cron.sh -o ~/quant-cron/vps_quant_cron.sh && chmod +x ~/quant-cron/vps_quant_cron.sh
#   3. Add 3 daily Taiwan-time (UTC+8) crontab entries (or run via TZ=Asia/Taipei):
#        30 6,14,22 * * * TZ=Asia/Taipei $HOME/quant-cron/vps_quant_cron.sh dispatch >> $HOME/quant-cron/cron.log 2>&1

set -euo pipefail
export TZ="Asia/Taipei"

ENV_FILE="${QUANT_ENV_FILE:-$HOME/.quant_cron.env}"
FALLBACK_ENV="$HOME/.alpha_cron.env"
REPO="howardKung/quant-strategy-lab"
WORKFLOW="quant_research_loop.yml"
BATCH_SIZE="${BATCH_SIZE:-4}"

if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
elif [[ -f "$FALLBACK_ENV" ]]; then
  # shellcheck disable=SC1090
  source "$FALLBACK_ENV"
fi

if [[ -z "${GH_PAT:-}" ]]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S TWT')] ERROR: GH_PAT not set in $ENV_FILE"
  exit 1
fi

CMD="${1:-dispatch}"
if [[ "$CMD" == "check" ]]; then
  HTTP=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "Authorization: Bearer $GH_PAT" \
    -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW")
  echo "[$(date '+%Y-%m-%d %H:%M:%S TWT')] CHECK $REPO/$WORKFLOW -> HTTP $HTTP"
  exit 0
fi

HTTP=$(curl -s -o /tmp/quant_dispatch_resp.txt -w "%{http_code}" \
  -X POST \
  -H "Authorization: Bearer $GH_PAT" \
  -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW/dispatches" \
  -d "{\"ref\":\"main\",\"inputs\":{\"batch_size\":\"$BATCH_SIZE\"}}")

echo "[$(date '+%Y-%m-%d %H:%M:%S TWT')] DISPATCH $REPO/$WORKFLOW (batch=$BATCH_SIZE) -> HTTP $HTTP"
if [[ "$HTTP" != "204" ]]; then
  cat /tmp/quant_dispatch_resp.txt
  echo ""
  exit 1
fi
