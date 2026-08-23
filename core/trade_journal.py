"""Trade Journal — SQLite storage for trades, rules, and analytics.

The journal is our most valuable asset: models change, strategies evolve,
but trade data is forever.
"""

import json
import csv
import io
import uuid
import sqlite3
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict
from pathlib import Path

import config

logger = logging.getLogger(__name__)


@dataclass
class MarketSnapshot:
    rsi_14: float | None = None
    macd_signal: str | None = None
    bb_position: str | None = None
    vwap_relation: str | None = None
    atr_14: float | None = None
    volume_ratio: float | None = None
    funding_rate: float | None = None
    open_interest_change_pct: float | None = None
    fear_greed_index: int | None = None
    order_book_imbalance: float | None = None


@dataclass
class LLMDecision:
    confidence: float = 0.0
    bullish_score: float = 0.0
    bearish_score: float = 0.0
    reasoning: str = ""
    raw_response: str = ""


@dataclass
class Reflection:
    analysis: str = ""
    new_rule: str | None = None
    performance_note: str = ""


@dataclass
class Trade:
    trade_id: str = ""
    timestamp_open: str = ""
    timestamp_close: str | None = None

    pair: str = ""
    direction: str = ""  # LONG / SHORT
    leverage: int = 1

    entry_price: float = 0.0
    exit_price: float | None = None
    stop_loss: float = 0.0
    take_profit_1: float = 0.0
    take_profit_2: float | None = None

    position_size_usdt: float = 0.0
    qty: float = 0.0
    pnl_usdt: float = 0.0
    pnl_pct: float = 0.0
    fees_usdt: float = 0.0
    net_pnl_usdt: float = 0.0

    balance_before: float = 0.0
    balance_after: float = 0.0

    llm_model: str = ""
    llm_decision: LLMDecision = field(default_factory=LLMDecision)
    market_snapshot: MarketSnapshot = field(default_factory=MarketSnapshot)

    active_rules: list[str] = field(default_factory=list)
    triggered_rules: list[str] = field(default_factory=list)
    reflection: Reflection = field(default_factory=Reflection)

    exit_reason: str = ""  # tp1_hit, sl_hit, trailing_stop, manual, time_limit
    tags: list[str] = field(default_factory=list)
    status: str = "open"  # open / closed


class TradeJournal:
    """SQLite-backed trade journal with analytics."""

    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or config.DB_PATH
        self._conn: sqlite3.Connection | None = None
        self._init_db()

    def _init_db(self):
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS trades (
                trade_id TEXT PRIMARY KEY,
                timestamp_open TEXT NOT NULL,
                timestamp_close TEXT,
                pair TEXT NOT NULL,
                direction TEXT NOT NULL,
                leverage INTEGER DEFAULT 1,
                entry_price REAL NOT NULL,
                exit_price REAL,
                stop_loss REAL,
                take_profit_1 REAL,
                take_profit_2 REAL,
                position_size_usdt REAL,
                pnl_usdt REAL DEFAULT 0,
                pnl_pct REAL DEFAULT 0,
                fees_usdt REAL DEFAULT 0,
                net_pnl_usdt REAL DEFAULT 0,
                balance_before REAL,
                balance_after REAL,
                llm_model TEXT,
                llm_decision TEXT,
                market_snapshot TEXT,
                active_rules TEXT,
                triggered_rules TEXT,
                reflection TEXT,
                exit_reason TEXT,
                tags TEXT,
                status TEXT DEFAULT 'open'
            );

            CREATE TABLE IF NOT EXISTS rules (
                rule_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                from_trade_id TEXT,
                condition TEXT NOT NULL,
                action TEXT NOT NULL,
                evidence TEXT,
                active INTEGER DEFAULT 1,
                hit_count INTEGER DEFAULT 0,
                success_count INTEGER DEFAULT 0,
                FOREIGN KEY (from_trade_id) REFERENCES trades(trade_id)
            );

            CREATE TABLE IF NOT EXISTS daily_stats (
                date TEXT PRIMARY KEY,
                trades_count INTEGER DEFAULT 0,
                wins INTEGER DEFAULT 0,
                losses INTEGER DEFAULT 0,
                total_pnl REAL DEFAULT 0,
                total_fees REAL DEFAULT 0,
                balance_start REAL,
                balance_end REAL,
                max_drawdown_pct REAL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS partial_closes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                close_pct REAL NOT NULL,
                qty REAL NOT NULL,
                exit_price REAL NOT NULL,
                pnl_usdt REAL DEFAULT 0,
                exit_reason TEXT NOT NULL,
                FOREIGN KEY (trade_id) REFERENCES trades(trade_id)
            );

            CREATE INDEX IF NOT EXISTS idx_trades_pair ON trades(pair);
            CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
            CREATE INDEX IF NOT EXISTS idx_trades_timestamp ON trades(timestamp_open);
            CREATE INDEX IF NOT EXISTS idx_partial_trade ON partial_closes(trade_id);
        """)
        self._conn.commit()

        # Migration: add qty column for existing databases
        try:
            self._conn.execute("ALTER TABLE trades ADD COLUMN qty REAL DEFAULT 0")
            self._conn.commit()
        except sqlite3.OperationalError:
            pass  # Column already exists

    # --- Trades ---

    def open_trade(self, trade: Trade) -> str:
        if not trade.trade_id:
            trade.trade_id = str(uuid.uuid4())[:8]
        if not trade.timestamp_open:
            trade.timestamp_open = datetime.now(timezone.utc).isoformat()
        trade.status = "open"

        self._conn.execute(
            """INSERT INTO trades (
                trade_id, timestamp_open, pair, direction, leverage,
                entry_price, stop_loss, take_profit_1, take_profit_2,
                position_size_usdt, qty, balance_before, llm_model,
                llm_decision, market_snapshot, active_rules, tags, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                trade.trade_id, trade.timestamp_open, trade.pair,
                trade.direction, trade.leverage, trade.entry_price,
                trade.stop_loss, trade.take_profit_1, trade.take_profit_2,
                trade.position_size_usdt, trade.qty, trade.balance_before,
                trade.llm_model,
                json.dumps(asdict(trade.llm_decision)),
                json.dumps(asdict(trade.market_snapshot)),
                json.dumps(trade.active_rules),
                json.dumps(trade.tags),
                trade.status,
            ),
        )
        self._conn.commit()
        logger.info("Trade opened: %s %s %s @ %.2f", trade.trade_id, trade.direction, trade.pair, trade.entry_price)
        return trade.trade_id

    def close_trade(
        self,
        trade_id: str,
        exit_price: float,
        pnl_usdt: float,
        fees_usdt: float,
        balance_after: float,
        exit_reason: str,
    ):
        now = datetime.now(timezone.utc).isoformat()
        net_pnl = pnl_usdt - fees_usdt

        # Get trade to calculate pnl_pct
        row = self._conn.execute(
            "SELECT position_size_usdt, leverage FROM trades WHERE trade_id = ?",
            (trade_id,),
        ).fetchone()
        pnl_pct = (net_pnl / row["position_size_usdt"] * 100) if row and row["position_size_usdt"] else 0

        self._conn.execute(
            """UPDATE trades SET
                timestamp_close = ?, exit_price = ?, pnl_usdt = ?,
                pnl_pct = ?, fees_usdt = ?, net_pnl_usdt = ?,
                balance_after = ?, exit_reason = ?, status = 'closed'
            WHERE trade_id = ?""",
            (now, exit_price, pnl_usdt, pnl_pct, fees_usdt, net_pnl, balance_after, exit_reason, trade_id),
        )
        self._conn.commit()
        logger.info("Trade closed: %s exit=%.2f pnl=$%.2f (%s)", trade_id, exit_price, net_pnl, exit_reason)

    def save_reflection(self, trade_id: str, reflection: Reflection):
        self._conn.execute(
            "UPDATE trades SET reflection = ? WHERE trade_id = ?",
            (json.dumps(asdict(reflection)), trade_id),
        )
        self._conn.commit()

    def get_trade(self, trade_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM trades WHERE trade_id = ?", (trade_id,)).fetchone()
        return dict(row) if row else None

    def get_open_trades(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM trades WHERE status = 'open' ORDER BY timestamp_open DESC").fetchall()
        return [dict(r) for r in rows]

    def get_recent_trades(self, limit: int = 20) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM trades ORDER BY timestamp_open DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_closed_trades(self, limit: int = 100) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE status = 'closed' ORDER BY timestamp_close DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Rules ---

    def add_rule(self, condition: str, action: str, evidence: str, from_trade_id: str | None = None) -> str:
        rule_id = f"rule_{str(uuid.uuid4())[:6]}"
        self._conn.execute(
            """INSERT INTO rules (rule_id, created_at, from_trade_id, condition, action, evidence)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (rule_id, datetime.now(timezone.utc).isoformat(), from_trade_id, condition, action, evidence),
        )
        self._conn.commit()
        logger.info("New rule: %s — IF %s THEN %s", rule_id, condition[:50], action[:50])
        return rule_id

    def get_active_rules(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM rules WHERE active = 1 ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def update_rule_stats(self, rule_id: str, was_successful: bool):
        self._conn.execute(
            "UPDATE rules SET hit_count = hit_count + 1, success_count = success_count + ? WHERE rule_id = ?",
            (1 if was_successful else 0, rule_id),
        )
        self._conn.commit()

    def deactivate_rule(self, rule_id: str):
        self._conn.execute("UPDATE rules SET active = 0 WHERE rule_id = ?", (rule_id,))
        self._conn.commit()

    # --- Partial Closes ---

    def record_partial_close(
        self,
        trade_id: str,
        close_pct: float,
        qty: float,
        exit_price: float,
        pnl_usdt: float,
        exit_reason: str,
    ):
        """Record a partial position close (TP1/TP2 hit)."""
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """INSERT INTO partial_closes (trade_id, timestamp, close_pct, qty, exit_price, pnl_usdt, exit_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (trade_id, now, close_pct, qty, exit_price, pnl_usdt, exit_reason),
        )
        self._conn.commit()
        logger.info("Partial close: %s %s %.0f%% @ $%.2f pnl=$%.2f",
                     trade_id, exit_reason, close_pct, exit_price, pnl_usdt)

    def get_partial_closes(self, trade_id: str) -> list[dict]:
        """Get all partial closes for a trade."""
        rows = self._conn.execute(
            "SELECT * FROM partial_closes WHERE trade_id = ? ORDER BY timestamp",
            (trade_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Analytics ---

    def get_stats(self) -> dict:
        """Overall trading statistics."""
        row = self._conn.execute("""
            SELECT
                COUNT(*) as total_trades,
                SUM(CASE WHEN net_pnl_usdt > 0 THEN 1 ELSE 0 END) as wins,
                SUM(CASE WHEN net_pnl_usdt <= 0 THEN 1 ELSE 0 END) as losses,
                SUM(net_pnl_usdt) as total_pnl,
                SUM(fees_usdt) as total_fees,
                AVG(net_pnl_usdt) as avg_pnl,
                MAX(net_pnl_usdt) as best_trade,
                MIN(net_pnl_usdt) as worst_trade
            FROM trades WHERE status = 'closed'
        """).fetchone()
        d = dict(row)
        total = d["total_trades"] or 0
        wins = d["wins"] or 0
        d["win_rate"] = (wins / total * 100) if total > 0 else 0
        return d

    def get_equity_curve(self) -> list[dict]:
        """Balance over time for charting."""
        rows = self._conn.execute(
            """SELECT timestamp_close, balance_after, net_pnl_usdt
            FROM trades WHERE status = 'closed' AND balance_after IS NOT NULL
            ORDER BY timestamp_close"""
        ).fetchall()
        return [dict(r) for r in rows]

    def get_time_stats(self) -> dict:
        """Win rate and avg P&L by day-of-week and hour (UTC)."""
        rows = self._conn.execute("""
            SELECT timestamp_close, net_pnl_usdt
            FROM trades WHERE status = 'closed' AND timestamp_close IS NOT NULL
        """).fetchall()

        # Init buckets
        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        by_day = {d: {"wins": 0, "losses": 0, "total_pnl": 0.0} for d in day_names}
        by_hour = {h: {"wins": 0, "losses": 0, "total_pnl": 0.0} for h in range(24)}

        for r in rows:
            ts = r["timestamp_close"]
            pnl = r["net_pnl_usdt"] or 0
            try:
                dt = datetime.fromisoformat(ts)
            except (ValueError, TypeError):
                continue

            day = day_names[dt.weekday()]
            hour = dt.hour

            if pnl > 0:
                by_day[day]["wins"] += 1
                by_hour[hour]["wins"] += 1
            else:
                by_day[day]["losses"] += 1
                by_hour[hour]["losses"] += 1
            by_day[day]["total_pnl"] += pnl
            by_hour[hour]["total_pnl"] += pnl

        # Calculate win rates
        for bucket in list(by_day.values()) + list(by_hour.values()):
            total = bucket["wins"] + bucket["losses"]
            bucket["trades"] = total
            bucket["win_rate"] = round(bucket["wins"] / total * 100, 1) if total > 0 else 0
            bucket["avg_pnl"] = round(bucket["total_pnl"] / total, 2) if total > 0 else 0
            bucket["total_pnl"] = round(bucket["total_pnl"], 2)

        return {"by_day": by_day, "by_hour": by_hour}

    def get_stats_by_pair(self) -> list[dict]:
        rows = self._conn.execute("""
            SELECT pair,
                COUNT(*) as trades,
                SUM(CASE WHEN net_pnl_usdt > 0 THEN 1 ELSE 0 END) as wins,
                SUM(net_pnl_usdt) as total_pnl
            FROM trades WHERE status = 'closed'
            GROUP BY pair
        """).fetchall()
        return [dict(r) for r in rows]

    # --- Export ---

    def export_csv(self) -> str:
        """Export all trades to CSV string."""
        trades = self._conn.execute("SELECT * FROM trades ORDER BY timestamp_open").fetchall()
        if not trades:
            return ""
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=trades[0].keys())
        writer.writeheader()
        for t in trades:
            writer.writerow(dict(t))
        return output.getvalue()

    def export_json(self) -> str:
        """Export all trades to JSON string."""
        trades = self._conn.execute("SELECT * FROM trades ORDER BY timestamp_open").fetchall()
        return json.dumps([dict(t) for t in trades], indent=2)

    def backup(self, backup_dir: Path) -> Path:
        """Export full database to JSON backup file. Returns path to created file."""
        backup_dir.mkdir(parents=True, exist_ok=True)
        filename = f"journal_{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.json"
        filepath = backup_dir / filename

        trades = self._conn.execute("SELECT * FROM trades ORDER BY timestamp_open").fetchall()
        rules = self._conn.execute("SELECT * FROM rules ORDER BY created_at").fetchall()
        partials = self._conn.execute("SELECT * FROM partial_closes ORDER BY timestamp").fetchall()

        data = {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "trades": [dict(t) for t in trades],
            "rules": [dict(r) for r in rules],
            "partial_closes": [dict(p) for p in partials],
        }

        filepath.write_text(json.dumps(data, indent=2))
        logger.info("Backup saved: %s (%d trades, %d rules)", filepath.name, len(trades), len(rules))
        return filepath

    @staticmethod
    def cleanup_backups(backup_dir: Path, keep: int = 30):
        """Delete backup files older than `keep` most recent."""
        if not backup_dir.exists():
            return
        files = sorted(backup_dir.glob("journal_*.json"), key=lambda f: f.name, reverse=True)
        for old_file in files[keep:]:
            old_file.unlink()
            logger.info("Deleted old backup: %s", old_file.name)

    def close(self):
        if self._conn:
            self._conn.close()
