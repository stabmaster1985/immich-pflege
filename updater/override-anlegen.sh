#!/usr/bin/env bash
# immich-pflege – eigene Änderungen an der docker-compose.yml in Dateien verschieben, die kein
# Update anfasst:
#   environment, volumes und labels    -> docker-compose.override.yml
#   geänderter Port                   -> PFLEGE_PORT in der .env
# Danach wird die docker-compose.yml auf den Stand aus dem Repository zurückgesetzt. Eine Kopie
# des alten Stands bleibt in data/docker-compose.yml.vorher.
#
# Aufruf im Ordner von immich-pflege:   bash updater/override-anlegen.sh
# Noch ohne das Skript auf dem Server:  git fetch origin main && bash <(git show origin/main:updater/override-anlegen.sh)
set -euo pipefail

if [ ! -f docker-compose.yml ] || ! git rev-parse --git-dir >/dev/null 2>&1; then
  echo "Bitte im Ordner von immich-pflege aufrufen." >&2; exit 1
fi
if git diff --quiet HEAD -- docker-compose.yml; then
  echo "docker-compose.yml ist unverändert – nichts zu tun."; exit 0
fi
if [ -e docker-compose.override.yml ]; then
  echo "Es gibt schon eine docker-compose.override.yml – bitte die Änderungen von Hand übertragen:" >&2
  git diff HEAD -- docker-compose.yml >&2; exit 1
fi

orig="$(mktemp)"; trap 'rm -f "$orig"' EXIT
git show HEAD:docker-compose.yml >"$orig"

# Zeilen, die es im Repository-Stand nicht gibt, nach Abschnitt einsortieren
found="$(awk '
  NR == FNR { known[$0] = 1; next }
  /^    [A-Za-z_]+:/ { sec = $1; sub(/:.*/, "", sec) }
  ($0 in known) || /^[[:space:]]*(#|$)/ { next }
  /^    (labels|environment|volumes):[[:space:]]*$/ { next }  # neuer Abschnitt – die Einträge folgen
  /^    [A-Za-z_]+:/ { print "?\t" $0; next }
  sec == "environment" && /^      [A-Za-z_][A-Za-z0-9_]*:/ { sub(/^ +/, ""); print "E\t" $0; next }
  sec == "environment" && /^    +- [A-Za-z_][A-Za-z0-9_]*=/ {
    l = $0; sub(/^ +- /, "", l); k = l; sub(/=.*/, "", k); v = l; sub(/^[^=]*=/, "", v)
    gsub(/"/, "\\\"", v); print "E\t" k ": \"" v "\""; next }
  sec == "ports" {
    l = $0; sub(/^ +- */, "", l); gsub(/["\047]/, "", l)
    if (l ~ /:2222$/) { sub(/:2222$/, "", l); print "P\t" l } else print "?\t" $0
    next }
  sec == "volumes" && /^    +- / { sub(/^ +/, ""); print "V\t" $0; next }
  sec == "labels" && /^    +- / { sub(/^ +/, ""); print "L\t" $0; next }
  sec == "labels" && /^      [^ -][^:]*:/ { sub(/^ +/, ""); print "M\t" $0; next }
  { print "?\t" $0 }
' "$orig" docker-compose.yml)"

unknown="$(printf '%s\n' "$found" | sed -n 's/^?\t//p')"
env_lines="$(printf '%s\n' "$found" | sed -n 's/^E\t/      /p')"
vol_lines="$(printf '%s\n' "$found" | sed -n 's/^V\t/      /p')"
lab_list="$(printf '%s\n' "$found" | sed -n 's/^L\t/      /p')"
lab_map="$(printf '%s\n' "$found" | sed -n 's/^M\t/      /p')"
port="$(printf '%s\n' "$found" | sed -n 's/^P\t//p' | tail -n 1)"

if [ -n "$unknown" ]; then
  echo "Diese Änderungen kann das Skript nicht zuordnen – bitte von Hand übertragen, es wurde nichts geändert:" >&2
  printf '  %s\n' "$unknown" >&2; exit 1
fi
if [ -n "$lab_list" ] && [ -n "$lab_map" ]; then
  echo "Labels teils als Liste, teils als Zuordnung – bitte von Hand übertragen, es wurde nichts geändert." >&2; exit 1
fi
if [ -n "$port" ] && [ -f .env ] && grep -q '^PFLEGE_PORT=' .env && ! grep -qx "PFLEGE_PORT=$port" .env; then
  echo "In der .env steht schon ein anderer PFLEGE_PORT – bitte von Hand auf $port setzen, es wurde nichts geändert." >&2
  exit 1
fi

mkdir -p data
cp docker-compose.yml data/docker-compose.yml.vorher

if [ -n "$env_lines$vol_lines$lab_list$lab_map" ]; then
  {
    echo "# Eigene Einstellungen – wird von Updates nicht angefasst (angelegt aus der geänderten docker-compose.yml)"
    echo "services:"
    echo "  immich-pflege:"
    [ -z "$env_lines" ] || { echo "    environment:"; printf '%s\n' "$env_lines"; }
    [ -z "$vol_lines" ] || { echo "    volumes:"; printf '%s\n' "$vol_lines"; }
    [ -z "$lab_list$lab_map" ] || { echo "    labels:"; printf '%s\n' "$lab_list$lab_map"; }
  } >docker-compose.override.yml
  chmod 600 docker-compose.override.yml
  echo "Angelegt: docker-compose.override.yml"
fi
if [ -n "$port" ] && ! { [ -f .env ] && grep -qx "PFLEGE_PORT=$port" .env; }; then
  [ ! -s .env ] || [ -z "$(tail -c 1 .env)" ] || echo >>.env
  echo "PFLEGE_PORT=$port" >>.env
  echo "In .env eingetragen: PFLEGE_PORT=$port"
fi

git checkout -- docker-compose.yml
if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
  if ! docker compose config -q; then
    echo "docker compose meldet einen Fehler – alter Stand wiederhergestellt." >&2
    cp data/docker-compose.yml.vorher docker-compose.yml
    rm -f docker-compose.override.yml
    exit 1
  fi
fi
echo "docker-compose.yml ist wieder im Original (alter Stand: data/docker-compose.yml.vorher)."
echo "Prüfen mit:  docker compose config"
