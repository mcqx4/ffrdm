<h1 align="center">⚡ FFRDM — Project Alpha</h1>

<p align="center">
  <b>An autonomous money-making machine: an LLM-driven agent that hunts for opportunities and acts on them.</b><br>
  Demo vertical: aggressive crypto intraday trading on Bybit futures — Claude / DeepSeek does the market analysis, deterministic code holds the veto on every trade.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.13-blue?logo=python&logoColor=white" alt="Python 3.13">
  <img src="https://img.shields.io/badge/LLM-Claude%20Sonnet%20%2F%20DeepSeek%20V3.2-8A2BE2" alt="LLM">
  <img src="https://img.shields.io/badge/exchange-Bybit%20futures-f7a600" alt="Bybit">
  <img src="https://img.shields.io/badge/status-experimental-orange" alt="Experimental">
  <img src="https://img.shields.io/badge/license-MIT-green" alt="MIT">
</p>

> ⚠️ **Disclaimer.** This is an experimental research project, open-sourced as-is — parts of it are rough and unfinished. It trades with real leverage if you point it at a real account. Nothing here is financial advice; markets can and will take your money. Run it on **Bybit demo/testnet** (the default) unless you fully understand the code and accept the risk. The authors accept no liability for any losses.

**The experiment:** $20 → $1,000 through aggressive intraday trading with self-learning — an LLM decides *whether* and *what* to trade, pure-math risk management decides *whether it's allowed to*.

## Architecture

```
Data Collector (Bybit API, news, sentiment)
       │
  Context Builder (formats data for LLM)
       │
  Pre-Filter ── 7 technical signals, zero cost
       │          if < 2 signals → skip LLM
       │
  Quick Scan (LLM, low thinking) ── "is there a setup?"
       │
  Deep Analysis (LLM, full thinking) ── entry/SL/TP plan
       │
  Risk Manager (pure math, VETO power)
       │
  Execution Engine (Bybit orders)
       │
  Trade Journal (SQLite) ←── Self-Reflection (LLM, post-trade learning)
```

### Pre-Filter

Before every LLM call, a code-only pre-filter checks 7 signals:

| # | Signal | Fires when |
|---|--------|-----------|
| 1 | RSI extreme | RSI < 30 or > 70 |
| 2 | MACD cross | Bullish or bearish cross just happened |
| 3 | Bollinger Band | Price at lower/upper band or beyond |
| 4 | Volume spike | Volume > 1.5x average |
| 5 | Order book pressure | Imbalance > 0.60 or < 0.40 |
| 6 | Funding rate | abs(rate) > 0.01 |
| 7 | Fear & Greed | < 25 (extreme fear) or > 75 (extreme greed) |

If fewer than `PRE_FILTER_MIN_SIGNALS` (default 2) fire → LLM is skipped. Saves ~80-90% of LLM costs.

### LLM Providers

Switchable via `LLM_PROVIDER` in `.env`:

| Provider | Quick Scan | Deep Analysis | Cost/month |
|----------|-----------|--------------|------------|
| DeepSeek V3.2 | deepseek-chat | deepseek-reasoner | $3-9 |
| Claude Sonnet 4.6 | sonnet (low thinking) | sonnet (high thinking) | $60-150 |

### Risk Manager (code, not LLM)

- Max risk per trade: configurable (default 7%)
- Stop-loss: always, ATR-based (1.75x ATR)
- SL must be 2x away from liquidation price
- Daily loss limit: -15% → stop 24h
- Total drawdown: -30% from peak → full stop
- Max 2 simultaneous positions
- Max 60% exposure
- Adaptive leverage: confidence 0.90 → 10x, 0.85 → 7x, 0.80 → 5x, 0.75 → 3x
- Below 0.75 confidence → no trade

## Project Structure

```
.
├── main.py                  # Orchestrator — trading loop, pre-filter
├── config.py                # Central config from .env
├── core/
│   ├── data_collector.py    # Bybit market data, indicators, news, F&G
│   ├── context_builder.py   # Assembles LLM prompts (compact / full)
│   ├── llm_client.py        # Claude / DeepSeek unified interface
│   ├── quick_scan.py        # Fast LLM scan — "is there a setup?"
│   ├── deep_analysis.py     # Full LLM analysis — entry/SL/TP
│   ├── risk_manager.py      # Deterministic risk rules, VETO power
│   ├── execution_engine.py  # Bybit order placement
│   ├── trade_journal.py     # SQLite trade storage + analytics
│   └── self_reflection.py   # Post-trade LLM reflection, rule generation
├── web/
│   ├── app.py               # FastAPI dashboard + JSON API
│   └── templates/
│       └── dashboard.html   # Dashboard UI (Tailwind + Alpine.js)
├── prompts/
│   ├── quick_scan.md        # System prompt for quick scan
│   ├── deep_analysis.md     # System prompt for deep analysis
│   └── reflection.md        # System prompt for reflection
├── notifications/
│   └── telegram_bot.py      # Telegram alerts
├── deploy/
│   ├── setup.sh             # Oracle Cloud ARM server setup
│   └── alpha.service        # systemd service file
├── .env                     # API keys and config (not committed)
├── .env.example             # Template for .env
└── requirements.txt
```

## Quick Start

### 1. Clone and install

```bash
git clone https://github.com/mcqx4/ffrdm.git
cd ffrdm
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure

```bash
cp .env.example .env
# Edit .env — set API keys:
#   ANTHROPIC_API_KEY or DEEPSEEK_API_KEY
#   BYBIT_API_KEY + BYBIT_API_SECRET
```

### 3. Run

```bash
python main.py
```

Open http://localhost:8080 — click **Start** to begin trading.

## Configuration (.env)

### LLM

| Variable | Default | Description |
|----------|---------|-------------|
| `LLM_PROVIDER` | `claude` | `claude` or `deepseek` |
| `ANTHROPIC_API_KEY` | — | Claude API key |
| `DEEPSEEK_API_KEY` | — | DeepSeek API key |

### Exchange

| Variable | Default | Description |
|----------|---------|-------------|
| `BYBIT_API_KEY` | — | Bybit API key |
| `BYBIT_API_SECRET` | — | Bybit API secret |
| `BYBIT_TESTNET` | `true` | Use Bybit testnet |
| `BYBIT_DEMO` | `false` | Use Bybit demo trading |

### Trading

| Variable | Default | Description |
|----------|---------|-------------|
| `TRADING_PAIRS` | `BTC/USDT,ETH/USDT` | Comma-separated pairs |
| `SCAN_INTERVAL_SEC` | `120` | Seconds between scan cycles |
| `PRE_FILTER_MIN_SIGNALS` | `2` | Minimum signals to call LLM (1-7) |
| `MAX_POSITIONS` | `2` | Max simultaneous positions |
| `MAX_RISK_PER_TRADE_PCT` | `7.0` | Max % of balance per trade |
| `DAILY_LOSS_LIMIT_PCT` | `15.0` | Daily loss limit % |
| `TOTAL_DRAWDOWN_LIMIT_PCT` | `30.0` | Total drawdown limit % |
| `MAX_EXPOSURE_PCT` | `60.0` | Max total exposure % |

### Notifications

| Variable | Default | Description |
|----------|---------|-------------|
| `TELEGRAM_BOT_TOKEN` | — | Telegram bot token |
| `TELEGRAM_CHAT_ID` | — | Telegram chat ID for alerts |

### Web

| Variable | Default | Description |
|----------|---------|-------------|
| `WEB_HOST` | `0.0.0.0` | Dashboard host |
| `WEB_PORT` | `8080` | Dashboard port |

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Dashboard UI |
| POST | `/api/start` | Start trading loop |
| POST | `/api/stop` | Stop trading loop |
| GET | `/api/status` | Bot status, balance, pre-filter stats |
| GET | `/api/activity` | Recent activity feed (pre-filter, scans, trades) |
| GET | `/api/trades?limit=50` | Trade history |
| GET | `/api/equity` | Equity curve data |
| GET | `/api/rules` | Active self-learned trading rules |
| GET | `/api/stats` | Performance stats (overall + by pair) |
| GET | `/api/export/csv` | Download trades as CSV |

## Deployment (Oracle Cloud Free Tier)

Oracle Cloud Always Free tier: **4 ARM cores, 24 GB RAM, 10 TB bandwidth** — free forever.

### Steps

1. Sign up at [oracle.com/cloud/free](https://oracle.com/cloud/free) — pick **Frankfurt** or **Amsterdam** region (Bybit blocks US IPs)
2. Upgrade to Pay-As-You-Go (free resources stay free, gets provisioning priority)
3. Create **ARM A1** instance: 1 OCPU, 6 GB RAM, Ubuntu 24.04
4. Open port 8080 in VCN security list
5. SSH in and run:

```bash
# Copy project files
scp -r ./* alpha@<server-ip>:/home/alpha/project-alpha/

# Run setup
ssh alpha@<server-ip>
cd /home/alpha/project-alpha
bash deploy/setup.sh
```

6. Configure `.env` on the server and start:

```bash
sudo -u alpha cp .env.example .env
sudo -u alpha nano .env   # fill in API keys
sudo systemctl start alpha
sudo systemctl status alpha
```

Dashboard: `http://<server-ip>:8080`

Logs: `journalctl -u alpha -f`

## Cost Estimate

| Component | $/month |
|-----------|---------|
| LLM (DeepSeek, with pre-filter) | $1-3 |
| LLM (Claude, with pre-filter) | $5-15 |
| Server (Oracle Free Tier) | $0 |
| Bybit API | $0 |
| Data (Bybit, F&G, CryptoPanic free) | $0 |
| Telegram | $0 |
| **Total** | **$1-15** |

## Author

Built by [Artem Protasov](https://art-proto.com) — Head of AI · AI Architect · Founder. More projects on the [profile](https://github.com/mcqx4).

## License

[MIT](LICENSE)
