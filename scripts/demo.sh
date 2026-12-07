#!/usr/bin/env bash
# The CasePal interview demo on this machine. Synthetic data only; see docs/demo.md.
#
#   scripts/demo.sh up        start the stack, load the legal sources once, create a demo case
#   scripts/demo.sh case      create another fresh demo case (new client link)
#   scripts/demo.sh status    what is running, which model, how many legal sources
#   scripts/demo.sh reset     wipe all local data (cases, uploads, legal index) and start over
#   scripts/demo.sh down      stop the stack (data is kept)
set -euo pipefail

cd "$(dirname "$0")/.."
OUT=.data/demo
MARKER="$OUT/legal-index-provider"  # the index's vectors only fit the provider that made them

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
  if [[ -n $have ]]; then
    say "Model provider changed ($have -> $want): rebuilding the legal index"
    docker compose exec -T postgres psql -q -U postgres -d casepal_app \
      -c "TRUNCATE legal.chunks, legal.source_state" >/dev/null
  fi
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
  say "Starting the stack (first build takes a while)"
  docker compose up -d --build --wait
  ensure_legal_index
  new_case
  say "Ready. Presenter sheet: $OUT/HANDOUT.md   Story: docs/demo.md"
}

status() {
  docker compose ps --format 'table {{.Service}}\t{{.Status}}'
  echo
  echo "model provider (.env): $(provider)"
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
  status) status ;;
  reset)
    read -r -p "Delete all local CasePal data (cases, uploads, legal index)? [y/N] " answer
    [[ $answer == [yY] ]] || exit 0
    docker compose down -v
    rm -rf "$OUT"
    up
    ;;
  down) docker compose down ;;
  *) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
