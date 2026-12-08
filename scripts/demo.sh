#!/usr/bin/env bash
# The CasePal interview demo on this machine. Synthetic data only; see docs/demo.md.
#
#   scripts/demo.sh up           start the stack, load the legal sources once, create a demo case
#   scripts/demo.sh case         create another fresh demo case (new client link)
#   scripts/demo.sh save-report  keep the newest finished report (the rehearsal's) as a fallback
#   scripts/demo.sh eval         play synthetic clients against the stack, score the questioning
#   scripts/demo.sh offline      no model endpoint: scripted answers (config/demo), new case
#   scripts/demo.sh online       back to the model in .env, new case
#   scripts/demo.sh status       what is running, which model, how many legal sources
#   scripts/demo.sh reset        wipe all local data (cases, uploads, legal index) and start over
#   scripts/demo.sh down         stop the stack (data is kept)
set -euo pipefail

cd "$(dirname "$0")/.."
OUT=.data/demo
MARKER="$OUT/legal-index-provider"  # the index's vectors only fit the provider that made them
OFFLINE="$OUT/offline"              # present while the scripted model is running
SCRIPT=/app/config/demo/kuendigung.toml

say() { printf '\n== %s\n' "$*"; }
die() { printf 'demo: %s\n' "$*" >&2; exit 1; }

# Only this one key is read from .env; the rest stays with docker compose.
provider() {
  local value
  value=$(grep -E '^CASEPAL_LLM_PROVIDER=' .env 2>/dev/null | tail -n1 | cut -d= -f2- | sed 's/[[:space:]]*#.*//; s/[[:space:]]//g')
  echo "${value:-mock}"
}

preflight() {
  command -v docker >/dev/null || die "docker is not installed"
  docker info >/dev/null 2>&1 || die "docker is not running"
  command -v uv >/dev/null || die "uv is not installed"
  [[ -f .env ]] || die "no .env: cp .env.example .env and fill in the local values"
  if [[ $(provider) != azure ]]; then
    echo "note: CASEPAL_LLM_PROVIDER is '$(provider)'. The demo is meant for azure; the mock model"
    echo "      gives canned answers (fine for a dry run, not for the interview)."
  fi
}

legal() { docker compose exec -T worker python -m casepal_legal "$@"; }

ensure_legal_index() {
  local want have=""
  want=$(provider)
  [[ -f $MARKER ]] && have=$(cat "$MARKER")
  if [[ $have == "$want" ]]; then
    echo "legal index: built with '$want', kept"
    return
  fi
  # Unknown or other provider (also an index loaded by hand before this script): start clean, or
  # unchanged documents would keep vectors from another model.
  say "Legal index built for '${have:-unknown}', needed for '$want': rebuilding it"
  docker compose exec -T postgres psql -q -U postgres -d casepal_app \
    -c "TRUNCATE legal.chunks, legal.source_state" >/dev/null
  say "Loading public legal sources (statutes, then decisions; a few minutes)"
  legal ingest --source gii
  legal ingest --source neuris --limit 40 || echo "warning: NeuRIS decisions not loaded; statutes are enough for the demo"
  mkdir -p "$OUT"
  echo "$want" >"$MARKER"
}

new_case() {
  say "Creating the demo case"
  uv run --quiet python -m casepal_api.demo --out "$OUT"
}

up() {
  preflight
  rm -f "$OFFLINE"
  say "Starting the stack (first build takes a while)"
  docker compose up -d --build --wait
  ensure_legal_index
  new_case
  say "Ready. Presenter sheet: $OUT/HANDOUT.md   Story: docs/demo.md"
}

# The scripted model needs no endpoint. The legal index stays as it is: its vectors were made by
# the real model, but sources are still found by norm and by keyword, which is what the report uses.
offline() {
  say "Switching to the scripted model (no model endpoint needed)"
  CASEPAL_LLM_PROVIDER=mock CASEPAL_LLM_MOCK_SCRIPT=$SCRIPT docker compose up -d --wait api worker
  mkdir -p "$OUT" && touch "$OFFLINE"
  new_case
  say "Offline mode. Answers and assessments are prepared (marked 'Demo-Modus' in the report)."
}

online() {
  say "Switching back to the model in .env"
  docker compose up -d --wait api worker
  rm -f "$OFFLINE"
  new_case
}

save_report() {
  say "Keeping the newest finished report"
  uv run --quiet python -m casepal_api.demo --save-report --out "$OUT"
}

status() {
  docker compose ps --format 'table {{.Service}}\t{{.Status}}'
  echo
  if [[ -f $OFFLINE ]]; then
    echo "model: scripted (offline mode; 'scripts/demo.sh online' to switch back)"
  else
    echo "model provider (.env): $(provider)"
  fi
  echo "legal index built for: $(cat "$MARKER" 2>/dev/null || echo none)"
  if curl -fsS http://localhost:8000/healthz >/dev/null 2>&1; then
    echo "api: healthy"
    legal stats || true
  else
    echo "api: not reachable"
  fi
}

case "${1:-}" in
  up) up ;;
  case) preflight; new_case ;;
  save-report) save_report ;;
  eval) uv run --quiet python -m casepal_api.demo.intake_eval "${@:2}" ;;
  offline) preflight; offline ;;
  online) preflight; online ;;
  status) status ;;
  reset)
    read -r -p "Delete all local CasePal data (cases, uploads, legal index)? [y/N] " answer
    [[ $answer == [yY] ]] || exit 0
    docker compose down -v
    rm -rf "$OUT"
    up
    ;;
  down) docker compose down ;;
  *) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
