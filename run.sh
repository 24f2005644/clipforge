#!/usr/bin/env bash
# Start ClipForge locally in one command: Redis (if needed), RQ worker, API and web app.
# Usage: ./run.sh            then open the URL it prints (normally http://localhost:5173)
# Ctrl+C stops everything this script started. Ports already in use are skipped:
# API_PORT / WEB_PORT pick where to start looking (default 8000 / 5173).
set -euo pipefail

cd "$(dirname "$0")"

die() { echo "error: $*" >&2; exit 1; }

# Under WSL, `npm` may be the Windows one: the web dev server then runs as a Windows process.
WIN_NPM=false
[[ "$(command -v npm)" == /mnt/* ]] && WIN_NPM=true

port_busy() {
  ss -ltn 2>/dev/null | grep -qE "[:.]$1\s" && return 0
  $WIN_NPM && netstat.exe -an 2>/dev/null | tr -d '\r' | grep -qE "[:.]$1\s.*LISTENING"
}

# First free port starting at $1 (another app may already use the usual one).
free_port() {
  local port=$1
  while port_busy "$port"; do
    port=$((port + 1))
    (( port < $1 + 50 )) || die "no free port near $1"
  done
  echo "$port"
}

for cmd in uv npm ffmpeg redis-cli redis-server setsid; do
  command -v "$cmd" >/dev/null || die "'$cmd' is not installed"
done
[[ -f .env ]] || die "no .env file: run 'cp .env.example .env' and set GROQ_API_KEY"

if pgrep -f "rq worker clipforge" >/dev/null; then
  die "a ClipForge worker is already running (is ./run.sh open in another terminal?)"
fi

API_PORT=$(free_port "${API_PORT:-8000}")
WEB_PORT=$(free_port "${WEB_PORT:-5173}")
export API_URL="http://localhost:$API_PORT" # the web dev server forwards /api here
$WIN_NPM && export WSLENV="${WSLENV:+$WSLENV:}API_URL" # pass it on to Windows npm

pids=()
started_redis=false

cleanup() {
  trap - INT TERM EXIT
  echo
  echo "Stopping ClipForge..."
  for pid in "${pids[@]}"; do
    kill -TERM -- "-$pid" 2>/dev/null || true # the whole process group (uv/npm and children)
  done
  # A Windows Vite doesn't get Linux signals: stop it by its command line (our port only).
  if $WIN_NPM; then
    powershell.exe -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" |
      Where-Object { \$_.CommandLine -like '*clipforge*vite*--port $WEB_PORT *' } |
      ForEach-Object { taskkill.exe /PID \$_.ProcessId /T /F | Out-Null }" >/dev/null 2>&1 || true
  fi
  wait 2>/dev/null || true
  if $started_redis; then
    redis-cli shutdown nosave >/dev/null 2>&1 || true
  fi
  echo "Stopped."
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# Each service runs in its own process group, with its output prefixed by its name.
start() {
  local name=$1 color=$2
  shift 2
  setsid "$@" > >(sed -u "s/^/\x1b[${color}m[${name}]\x1b[0m /") 2>&1 &
  pids+=($!)
}

if ! redis-cli ping >/dev/null 2>&1; then
  echo "Starting Redis..."
  redis-server --daemonize yes --save "" --appendonly no >/dev/null
  started_redis=true
  for _ in {1..20}; do redis-cli ping >/dev/null 2>&1 && break; sleep 0.25; done
  redis-cli ping >/dev/null 2>&1 || die "Redis did not start"
fi

uv sync --quiet
if [[ ! -d web/node_modules ]]; then
  echo "Installing web dependencies (first run only)..."
  (cd web && npm install --no-audit --no-fund)
fi

start worker 35 uv run rq worker clipforge
start api 36 uv run uvicorn api.main:app --port "$API_PORT"
start web 32 npm --prefix web run dev -- --port "$WEB_PORT" --strictPort --clearScreen false

for _ in {1..60}; do
  curl -sf "http://localhost:$API_PORT/health" >/dev/null 2>&1 && break
  sleep 0.5
done

echo
echo -e "\x1b[1mClipForge is running: http://localhost:$WEB_PORT\x1b[0m   (API docs: http://localhost:$API_PORT/docs)"
echo "Press Ctrl+C to stop."
echo

# If any service dies, stop the rest instead of leaving a half-working app.
wait -n "${pids[@]}" || true
echo "A service exited; shutting down."
