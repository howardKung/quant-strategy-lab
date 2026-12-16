#!/usr/bin/env bash
# Antigravity Division 4: Independent Contabo VPS Punctual Dispatcher
# Strictly isolated from Division 2/3 alpha_cron.sh!
#
# Usage on Contabo VPS (zero-delay replacement for GitHub Actions free-tier cron):
#   1. Ensure your GitHub Fine-Grained PAT in ~/.quant_cron.env (chmod 600) has
#      "Actions: Read and write" on howardKung/quant-strategy-lab:
#        printf 'GH_PAT=%s\n' '<YOUR_GITHUB_PAT>' > ~/.quant_cron.env && chmod 600 ~/.quant_cron.env
#   2. Install / update script:
#        mkdir -p ~/quant-cron && curl -fsSL https://raw.githubusercontent.com/howardKung/quant-strategy-lab/main/scripts/vps_quant_cron.sh -o ~/quant-cron/vps_quant_cron.sh && chmod +x ~/quant-cron/vps_quant_cron.sh
#   3. Add Taiwan-time (UTC+8) crontab entries:
#        # Daily 3x Research Loop + TW/US/Crypto 1D Probation Settlement (06:30 / 14:30 / 22:30 TWT)
#        30 6,14,22 * * * TZ=Asia/Taipei $HOME/quant-cron/vps_quant_cron.sh dispatch >> $HOME/quant-cron/cron.log 2>&1
#        # Native 4H + 08:05 TWT Crypto 1D Close Probation (00:05 / 04:05 / 08:05 / 12:05 / 16:05 / 20:05 TWT)
#        5 0,4,8,12,16,20 * * * TZ=Asia/Taipei $HOME/quant-cron/vps_quant_cron.sh crypto >> $HOME/quant-cron/cron.log 2>&1

set -euo pipefail
export TZ="Asia/Taipei"

ENV_FILE="${QUANT_ENV_FILE:-$HOME/.quant_cron.env}"
FALLBACK_ENV="$HOME/.alpha_cron.env"
REPO="howardKung/quant-strategy-lab"
DAILY_WORKFLOW="quant_research_loop.yml"
CRYPTO_WORKFLOW="crypto_4h_probation.yml"
BATCH_SIZE="${BATCH_SIZE:-4}"
DRY_RUN="${DRY_RUN:-0}"

if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
elif [[ -f "$FALLBACK_ENV" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$FALLBACK_ENV"
  set +a
fi

dispatch_workflow() {
  local workflow="$1"
  local inputs_json="$2"
  local now_log
  now_log="$(date '+%Y-%m-%d %H:%M:%S TWT')"

  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[$now_log] [DRY-RUN] DISPATCH $REPO/$workflow inputs=$inputs_json"
    return 0
  fi

  if [[ -z "${GH_PAT:-}" ]]; then
    echo "[$now_log] ERROR: GH_PAT not set in $ENV_FILE (or $FALLBACK_ENV)" >&2
    exit 1
  fi

  local http
  http=$(curl -sS -o /tmp/quant_dispatch_resp.txt -w "%{http_code}" \
    -X POST \
    -H "Authorization: Bearer $GH_PAT" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -H "Content-Type: application/json" \
    "https://api.github.com/repos/$REPO/actions/workflows/$workflow/dispatches" \
    -d "{\"ref\":\"main\",\"inputs\":$inputs_json}")

  echo "[$now_log] DISPATCH $REPO/$workflow inputs=$inputs_json -> HTTP $http"
  if [[ "$http" != "204" ]]; then
    cat /tmp/quant_dispatch_resp.txt 2>/dev/null || true
    echo ""
    exit 1
  fi
}

check_workflows() {
  local now_log
  now_log="$(date '+%Y-%m-%d %H:%M:%S TWT')"
  if [[ -z "${GH_PAT:-}" ]]; then
    echo "[$now_log] ERROR: GH_PAT not set in $ENV_FILE (or $FALLBACK_ENV)" >&2
    exit 1
  fi
  for wf in "$DAILY_WORKFLOW" "$CRYPTO_WORKFLOW"; do
    local http
    http=$(curl -s -o /dev/null -w "%{http_code}" \
      -H "Authorization: Bearer $GH_PAT" \
      -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/$REPO/actions/workflows/$wf")
    echo "[$now_log] CHECK $REPO/$wf -> HTTP $http"
    if [[ "$http" != "200" ]]; then
      exit 1
    fi
  done
}

CMD="${1:-dispatch}"
case "$CMD" in
  check)
    check_workflows
    ;;
  dispatch)
    dispatch_workflow "$DAILY_WORKFLOW" "{\"batch_size\":\"$BATCH_SIZE\"}"
    ;;
  crypto)
    TWT_HOUR="${MOCK_TWT_HOUR:-$(date '+%H')}"
    if [[ "$((10#$TWT_HOUR))" -eq 8 ]]; then
      dispatch_workflow "$CRYPTO_WORKFLOW" '{"mode":"crypto_all"}'
    else
      dispatch_workflow "$CRYPTO_WORKFLOW" '{"mode":"only_4h"}'
    fi
    ;;
  crypto-all)
    dispatch_workflow "$CRYPTO_WORKFLOW" '{"mode":"crypto_all"}'
    ;;
  crypto-4h)
    dispatch_workflow "$CRYPTO_WORKFLOW" '{"mode":"only_4h"}'
    ;;
  *)
    echo "Usage: $0 {check|dispatch|crypto|crypto-all|crypto-4h}" >&2
    exit 1
    ;;
esac
