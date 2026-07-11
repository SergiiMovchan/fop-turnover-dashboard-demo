#!/usr/bin/env bash
# Run all clients locally for development and testing.
# Each client runs in the background on its own port.
# Stop with: ./run_local.sh stop
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CLIENTS_DIR="$SCRIPT_DIR/clients"
PORTS_FILE="$CLIENTS_DIR/ports.json"
PID_FILE="$SCRIPT_DIR/.run_local.pids"

start() {
    if [ -f "$PID_FILE" ]; then
        echo "Already running (found $PID_FILE). First: ./run_local.sh stop"
        exit 1
    fi

    if [ ! -f "$PORTS_FILE" ]; then
        echo "No clients. Add one with: python3 manage_clients.py add <name>"
        exit 1
    fi

    > "$PID_FILE"

    python3 - <<'PYEOF'
import json, os, subprocess, sys

script_dir = os.environ["SCRIPT_DIR"]
clients_dir = os.path.join(script_dir, "clients")
ports = json.load(open(os.path.join(clients_dir, "ports.json")))
pid_file = os.path.join(script_dir, ".run_local.pids")

for client, port in ports.items():
    env_path = os.path.join(clients_dir, client, ".env")
    if not os.path.exists(env_path):
        print(f"  ✗ {client}: no .env, skipping")
        continue

    env = os.environ.copy()
    for line in open(env_path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()

    log = open(os.path.join(clients_dir, client, "streamlit.log"), "w")
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "streamlit", "run", "app.py",
            "--server.port", str(port),
            "--server.address", "localhost",
            "--server.headless", "true",
            "--browser.gatherUsageStats", "false",
        ],
        cwd=script_dir,
        env=env,
        stdout=log,
        stderr=log,
    )
    with open(pid_file, "a") as f:
        f.write(f"{proc.pid}\n")
    print(f"  ✓ {client} → http://localhost:{port}  (PID {proc.pid})")
PYEOF

    echo ""
    echo "All clients started. Stop with: ./run_local.sh stop"
}

stop() {
    if [ ! -f "$PID_FILE" ]; then
        echo "No running processes."
        return
    fi
    while read -r pid; do
        kill "$pid" 2>/dev/null && echo "  Stopped PID $pid" || true
    done < "$PID_FILE"
    rm -f "$PID_FILE"
    echo "Done."
}

status() {
    python3 - <<'PYEOF'
import json, os
script_dir = os.environ["SCRIPT_DIR"]
ports = json.load(open(os.path.join(script_dir, "clients/ports.json")))
pid_file = os.path.join(script_dir, ".run_local.pids")
pids = open(pid_file).read().split() if os.path.exists(pid_file) else []

print(f"{'Client':<20} {'Port':<8} {'URL':<30} {'Status'}")
print("-" * 75)
for client, port in ports.items():
    url = f"http://localhost:{port}"
    running = any(os.path.exists(f"/proc/{p}") for p in pids) if pids else False
    status = "✓ running" if running else "✗ stopped"
    print(f"{client:<20} {port:<8} {url:<30} {status}")
PYEOF
}

export SCRIPT_DIR="$SCRIPT_DIR"

case "${1:-start}" in
    start)  start ;;
    stop)   stop ;;
    status) status ;;
    restart) stop; sleep 1; start ;;
    *)
        echo "Usage: $0 {start|stop|status|restart}"
        exit 1
        ;;
esac
