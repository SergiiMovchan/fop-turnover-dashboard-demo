#!/usr/bin/env bash
# Deploy the FinMap FOP dashboard on a clean Ubuntu 24.04 VM.
# Run as root: bash deploy.sh
set -euo pipefail

APP_DIR="/opt/finmap"
REPO_URL="https://github.com/YOUR_USER/YOUR_REPO.git"  # replace
DOMAIN="YOUR_DOMAIN"                                    # replace

echo "=== [1/6] System dependencies ==="
apt-get update -q
apt-get install -y python3 python3-venv python3-pip nginx certbot python3-certbot-nginx apache2-utils git

echo "=== [2/6] User and directory ==="
id -u finmap &>/dev/null || useradd -r -s /bin/false -d "$APP_DIR" finmap
mkdir -p "$APP_DIR"
git -C "$APP_DIR" pull 2>/dev/null || git clone "$REPO_URL" "$APP_DIR"
chown -R finmap:finmap "$APP_DIR"

echo "=== [3/6] Python venv ==="
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip
"$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

echo "=== [4/6] systemd service per client ==="
python3 - <<'PYEOF'
import json, os, subprocess

app_dir = "/opt/finmap"
template = open(f"{app_dir}/deploy/finmap-client.service.template").read()
ports = json.load(open(f"{app_dir}/clients/ports.json"))

for client, port in ports.items():
    unit = template.replace("{{CLIENT_NAME}}", client).replace("{{PORT}}", str(port))
    # Fix the fop_config.json path for the VM layout
    env_path = f"{app_dir}/clients/{client}/.env"
    env = open(env_path).read()
    env = env.replace(
        env.split("FOP_CONFIG_PATH=")[1].split("\n")[0],
        f"{app_dir}/clients/{client}/fop_config.json"
    )
    open(env_path, "w").write(env)

    unit_path = f"/etc/systemd/system/finmap-{client}.service"
    open(unit_path, "w").write(unit)
    subprocess.run(["systemctl", "enable", f"finmap-{client}"], check=True)
    subprocess.run(["systemctl", "restart", f"finmap-{client}"], check=True)
    print(f"  ✓ finmap-{client} → port {port}")
PYEOF

echo "=== [5/6] nginx + HTTPS ==="
mkdir -p /etc/nginx/htpasswd

# Basic Auth passwords — generated if the file does not exist yet
python3 - <<'PYEOF'
import json, os, subprocess, secrets, string

app_dir = "/opt/finmap"
ports = json.load(open(f"{app_dir}/clients/ports.json"))

for client in ports:
    htpasswd_file = f"/etc/nginx/htpasswd/{client}"
    if not os.path.exists(htpasswd_file):
        password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
        subprocess.run(["htpasswd", "-cb", htpasswd_file, client, password], check=True)
        print(f"  ✓ {client} login: {client}  password: {password}  ← SAVE THIS!")
    else:
        print(f"  · {client} htpasswd already exists, skipping")
PYEOF

cp "$APP_DIR/deploy/nginx.conf" /etc/nginx/sites-available/finmap
sed -i "s/YOUR_DOMAIN/$DOMAIN/g" /etc/nginx/sites-available/finmap
ln -sf /etc/nginx/sites-available/finmap /etc/nginx/sites-enabled/finmap
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "admin@$DOMAIN"
systemctl reload nginx

echo "=== [6/6] Done ==="
echo "Dashboard available at https://$DOMAIN"
