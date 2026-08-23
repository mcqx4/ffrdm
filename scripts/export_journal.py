#!/usr/bin/env python3
"""Export trade journal to CSV and JSON files."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.trade_journal import TradeJournal
import config


def main():
    journal = TradeJournal()

    # CSV
    csv_data = journal.export_csv()
    if csv_data:
        csv_path = config.BASE_DIR / "trades_export.csv"
        csv_path.write_text(csv_data)
        print(f"CSV exported: {csv_path}")
    else:
        print("No trades to export.")

    # JSON
    json_data = journal.export_json()
    if json_data and json_data != "[]":
        json_path = config.BASE_DIR / "trades_export.json"
        json_path.write_text(json_data)
        print(f"JSON exported: {json_path}")

    # Stats
    stats = journal.get_stats()
    print(f"\nStats: {stats}")

    journal.close()


if __name__ == "__main__":
    main()
