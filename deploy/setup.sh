#!/usr/bin/env bash
# Project Alpha — Oracle Cloud ARM (Ubuntu 24.04) setup script
# Usage: ssh into your instance, then run:
#   curl -sSL <raw-url> | bash
# Or: scp this file to the server and run: bash setup.sh
set -euo pipefail

echo "=== Project Alpha — Server Setup ==="

# --- System packages ---
echo "[1/6] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3.13 python3.13-venv python3-pip git nginx ufw

# --- Firewall ---
echo "[2/6] Configuring firewall..."
sudo ufw allow OpenSSH
sudo ufw allow 8080/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable

# --- App user ---
echo "[3/6] Setting up app user..."
if ! id -u alpha &>/dev/null; then
    sudo useradd -m -s /bin/bash alpha
fi

# --- Clone project ---
echo "[4/6] Setting up project..."
APP_DIR=/home/alpha/project-alpha

if [ ! -d "$APP_DIR" ]; then
    sudo mkdir -p "$APP_DIR"
    sudo chown alpha:alpha "$APP_DIR"
    echo "  -> Created $APP_DIR"
    echo "  -> Now copy your project files here (scp or git clone)"
else
    echo "  -> $APP_DIR already exists"
fi

# --- Python venv ---
echo "[5/6] Setting up Python virtual environment..."
sudo -u alpha bash -c "
    cd $APP_DIR
    python3.13 -m venv .venv
    .venv/bin/pip install --upgrade pip
    if [ -f requirements.txt ]; then
        .venv/bin/pip install -r requirements.txt
    fi
"

# --- Systemd service ---
echo "[6/6] Installing systemd service..."
sudo cp "$APP_DIR/deploy/alpha.service" /etc/systemd/system/alpha.service
sudo systemctl daemon-reload
sudo systemctl enable alpha.service

echo ""
echo "=== Setup complete! ==="
echo ""
echo "Next steps:"
echo "  1. Copy your project files to $APP_DIR"
echo "  2. Copy .env.example to .env and fill in API keys:"
echo "     sudo -u alpha cp $APP_DIR/.env.example $APP_DIR/.env"
echo "     sudo -u alpha nano $APP_DIR/.env"
echo "  3. Start the bot:"
echo "     sudo systemctl start alpha"
echo "  4. Check status:"
echo "     sudo systemctl status alpha"
echo "     journalctl -u alpha -f"
echo "  5. Open dashboard: http://<your-server-ip>:8080"
echo ""
echo "Optional — Nginx reverse proxy (for HTTPS later):"
echo "  See deploy/nginx.conf or set up with certbot"
