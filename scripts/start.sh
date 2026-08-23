#!/bin/bash
# PROJECT ALPHA — Start Script
set -e

cd "$(dirname "$0")/.."

echo "=== PROJECT ALPHA ==="
echo "Starting trading system..."

# Activate venv if exists
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

# Check .env
if [ ! -f ".env" ]; then
    echo "ERROR: .env file not found. Copy .env.example to .env and fill in your keys."
    exit 1
fi

# Start web UI in background
echo "Starting web dashboard on port ${WEB_PORT:-8080}..."
python -m uvicorn web.app:app --host ${WEB_HOST:-0.0.0.0} --port ${WEB_PORT:-8080} &
WEB_PID=$!

# Start main trading bot
echo "Starting trading bot..."
python main.py &
BOT_PID=$!

echo "Web UI PID: $WEB_PID"
echo "Bot PID: $BOT_PID"
echo "Dashboard: http://localhost:${WEB_PORT:-8080}"

# Wait for both
wait $BOT_PID $WEB_PID
