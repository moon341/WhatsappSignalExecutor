"""SQLite trade and signal-history storage for the WhatsApp/MT5 bridge."""

import json
import os
import sqlite3
from datetime import datetime
import shlex


ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB_PATH = os.path.join(ROOT, "logs", "trade_history.sqlite3")


def deep_merge(base, override):
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config():
    config = {}
    for filename in ("config.json", "config.local.json"):
        path = os.path.join(ROOT, filename)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    config = deep_merge(config, json.load(handle))
            except (json.JSONDecodeError, OSError):
                pass
    return config


def resolve_default_paths():
    config = load_config()
    output_path = config.get("signal_file", {}).get("output_path", "")
    mt5_files_dir = os.path.dirname(output_path) if output_path else r"C:\Users\noman\OneDrive\文档\MT5-Test\MQL5\Files"
    ea_log = os.path.join(mt5_files_dir, "ea_trade_log.txt")
    monitor_log = os.path.join(ROOT, "logs", "monitor_trade_events.log")
    db_path = config.get("trade_history", {}).get("sqlite_path", DEFAULT_DB_PATH)
    return ea_log, monitor_log, db_path


SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    signal_id TEXT PRIMARY KEY,
    symbol TEXT,
    side TEXT,
    entry_min REAL,
    entry_max REAL,
    chosen_entry REAL,
    entry_offset_points INTEGER,
    sl REAL,
    tp REAL,
    status TEXT,
    ticket TEXT,
    created_at TEXT,
    updated_at TEXT,
    expires_at TEXT,
    raw_text TEXT
);

CREATE TABLE IF NOT EXISTS trades (
    ticket TEXT PRIMARY KEY,
    signal_id TEXT,
    symbol TEXT,
    side TEXT,
    open_price REAL,
    close_price REAL,
    sl REAL,
    tp REAL,
    profit REAL,
    open_time TEXT,
    close_time TEXT,
    status TEXT,
    updated_at TEXT,
    FOREIGN KEY(signal_id) REFERENCES signals(signal_id)
);

CREATE TABLE IF NOT EXISTS trade_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT,
    source TEXT,
    signal_id TEXT,
    ticket TEXT,
    event_type TEXT,
    payload TEXT,
    raw_line TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS trade_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT,
    ticket TEXT,
    symbol TEXT,
    side TEXT,
    open_price REAL,
    current_price REAL,
    profit REAL,
    profit_points REAL,
    sl REAL,
    tp REAL,
    status TEXT
);

CREATE INDEX IF NOT EXISTS idx_signals_status ON signals(status);
CREATE INDEX IF NOT EXISTS idx_trades_signal ON trades(signal_id);
CREATE INDEX IF NOT EXISTS idx_events_signal ON trade_events(signal_id);
"""


def parse_kv(payload):
    result = {}
    if "|" in payload:
        for item in payload.split("|"):
            if "=" in item:
                key, value = item.split("=", 1)
                result[key.strip()] = value.strip()
    else:
        try:
            tokens = shlex.split(payload)
        except ValueError:
            tokens = payload.split()
        for token in tokens:
            if "=" in token:
                key, value = token.split("=", 1)
                result[key.strip()] = value.strip()
    return result


def split_log_line(line):
    line = line.strip()
    if not line:
        return None
    if " | " in line:
        timestamp, payload = line.split(" | ", 1)
    else:
        timestamp, payload = "", line
    return timestamp, payload


def safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def ensure_db(db_path):
    os.makedirs(os.path.dirname(db_path) or ROOT, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    connection.commit()
    return connection


def event_type(payload):
    if "|" in payload:
        return payload.split("|", 1)[0].strip()
    stripped = payload.strip()
    if not stripped:
        return ""
    return stripped.split(None, 1)[0]


def update_signal(connection, timestamp, values, status, ticket=None):
    if values.get("entry"):
        entry_parts = values["entry"].split("-", 1)
        if len(entry_parts) == 2:
            values = dict(values)
            values["entryMin"] = entry_parts[0]
            values["entryMax"] = entry_parts[1]
    signal_id = values.get("signalId") or values.get("signal_id")
    if not signal_id:
        return

    row = connection.execute("SELECT * FROM signals WHERE signal_id=?", (signal_id,)).fetchone()
    if row is None:
        connection.execute(
            """INSERT INTO signals
               (signal_id, symbol, side, entry_min, entry_max, chosen_entry,
                entry_offset_points, sl, tp, status, ticket, created_at, updated_at, expires_at, raw_text)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                signal_id,
                values.get("symbol", ""),
                values.get("side", ""),
                safe_float(values.get("entryMin") or values.get("entry_min")),
                safe_float(values.get("entryMax") or values.get("entry_max")),
                safe_float(values.get("chosenEntry") or values.get("chosen_entry") or values.get("price")),
                safe_int(values.get("entryOffsetPoints") or values.get("entry_offset_points")),
                safe_float(values.get("sl")),
                safe_float(values.get("tp")),
                status,
                ticket or values.get("ticket", "") or None,
                timestamp,
                timestamp,
                values.get("expiresAt") or values.get("expires_at") or None,
                values.get("raw_text", "") or values.get("rawText", ""),
            ),
        )
    else:
        updates = {"status": status, "updated_at": timestamp}
        field_map = {
            "symbol": "symbol", "side": "side",
            "entryMin": "entry_min", "entry_min": "entry_min",
            "entryMax": "entry_max", "entry_max": "entry_max",
            "chosenEntry": "chosen_entry", "chosen_entry": "chosen_entry",
            "price": "chosen_entry",
            "entryOffsetPoints": "entry_offset_points", "entry_offset_points": "entry_offset_points",
            "sl": "sl", "tp": "tp",
            "expiresAt": "expires_at", "expires_at": "expires_at",
            "raw_text": "raw_text", "rawText": "raw_text",
        }
        for source, column in field_map.items():
            if source in values:
                if column in ("entry_min", "entry_max", "chosen_entry", "sl", "tp"):
                    updates[column] = safe_float(values[source])
                elif column == "entry_offset_points":
                    updates[column] = safe_int(values[source])
                else:
                    updates[column] = values[source]
        if ticket:
            updates["ticket"] = ticket
        elif values.get("ticket"):
            updates["ticket"] = values["ticket"]

        assignments = ", ".join(f"{column}=?" for column in updates)
        connection.execute(
            f"UPDATE signals SET {assignments} WHERE signal_id=?",
            tuple(updates.values()) + (signal_id,),
        )


def upsert_trade(connection, timestamp, values):
    ticket = values.get("ticket")
    if not ticket:
        return

    status = values.get("status", "OPEN")
    row = connection.execute("SELECT * FROM trades WHERE ticket=?", (ticket,)).fetchone()
    if row is None:
        connection.execute(
            """INSERT INTO trades
               (ticket, signal_id, symbol, side, open_price, close_price, sl, tp,
                profit, open_time, close_time, status, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                ticket,
                values.get("signalId") or values.get("signal_id"),
                values.get("symbol", ""),
                values.get("side", ""),
                safe_float(values.get("open_price")),
                safe_float(values.get("close_price")),
                safe_float(values.get("sl")),
                safe_float(values.get("tp")),
                safe_float(values.get("profit") or values.get("realized_profit")),
                timestamp if status == "OPEN" else None,
                timestamp if status == "CLOSED" else None,
                status,
                timestamp,
            ),
        )
    else:
        updates = {
            "symbol": values.get("symbol", row["symbol"]),
            "side": values.get("side", row["side"]),
            "status": status,
            "updated_at": timestamp,
        }
        for source, column in (
            ("open_price", "open_price"), ("close_price", "close_price"),
            ("sl", "sl"), ("tp", "tp"),
            ("profit", "profit"), ("realized_profit", "profit"),
        ):
            if source in values:
                updates[column] = safe_float(values[source])
        if status == "CLOSED":
            updates["close_time"] = values.get("close_time", timestamp)
        assignments = ", ".join(f"{column}=?" for column in updates)
        connection.execute(
            f"UPDATE trades SET {assignments} WHERE ticket=?",
            tuple(updates.values()) + (ticket,),
        )


def import_line(connection, source, timestamp, payload, raw_line, commit=True):
    values = parse_kv(payload)
    kind = event_type(payload)

    cursor = connection.execute(
        "INSERT OR IGNORE INTO trade_events(timestamp, source, signal_id, ticket, event_type, payload, raw_line) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (timestamp, source, values.get("signalId") or values.get("signal_id"), values.get("ticket"), kind, payload, raw_line),
    )
    if cursor.rowcount == 0:
        return False

    if kind in ("signal_state", "signal_detected", "signal_written", "queued_pending_signal", "pending_triggered", "expired_pending_signal", "order_placed", "order_failed", "processed_signal"):
        status_map = {
            "signal_detected": "DETECTED",
            "signal_written": "WRITTEN",
            "queued_pending_signal": "QUEUED_PENDING",
            "pending_triggered": "TRIGGERED",
            "expired_pending_signal": "EXPIRED",
            "order_failed": "FAILED",
            "processed_signal": "PROCESSED",
        }
        status = values.get("status") or status_map.get(kind)
        if kind == "order_placed":
            status = "WAITING_LIMIT" if values.get("type") == "LIMIT" else "EXECUTED"
        if status:
            update_signal(connection, timestamp, values, status, values.get("ticket"))

    if kind in ("trade_snapshot", "position_closed"):
        upsert_trade(connection, timestamp, values)
        if kind == "trade_snapshot":
            connection.execute(
                """INSERT INTO trade_snapshots
                   (timestamp,ticket,symbol,side,open_price,current_price,profit,profit_points,sl,tp,status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    timestamp, values.get("ticket"), values.get("symbol", ""), values.get("side", ""),
                    safe_float(values.get("open_price") or values.get("openPrice")),
                    safe_float(values.get("current_price") or values.get("currentPrice")),
                    safe_float(values.get("profit")), safe_float(values.get("profit_points")),
                    safe_float(values.get("sl")), safe_float(values.get("tp")), values.get("status", "OPEN"),
                ),
            )
        else:
            ticket = values.get("ticket")
            if ticket:
                connection.execute(
                    "UPDATE trades SET close_price=?, close_time=?, profit=?, status='CLOSED', updated_at=? WHERE ticket=?",
                    (
                        safe_float(values.get("close_price")), values.get("close_time", timestamp),
                        safe_float(values.get("realized_profit")), timestamp, ticket,
                    ),
                )

    if commit:
        connection.commit()
    return True


def import_log(connection, path, source, commit_each=True):
    if not path or not os.path.isfile(path):
        return 0
    imported = 0
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            split = split_log_line(line)
            if not split:
                continue
            timestamp, payload = split
            if import_line(connection, source, timestamp, payload, line.strip(), commit=commit_each):
                imported += 1
    return imported


def rebuild_trade_history(db_path=None, ea_log=None, monitor_log=None):
    resolved_ea_log, resolved_monitor_log, resolved_db = resolve_default_paths()
    if db_path is None:
        db_path = resolved_db
    if ea_log is None:
        ea_log = resolved_ea_log
    if monitor_log is None:
        monitor_log = resolved_monitor_log

    connection = ensure_db(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        for table in ("trade_snapshots", "trade_events", "trades", "signals"):
            connection.execute(f"DELETE FROM {table}")
        ea_count = import_log(connection, ea_log, "ea", commit_each=False)
        monitor_count = import_log(connection, monitor_log, "monitor", commit_each=False)
        connection.commit()
        return connection, {"ea": ea_count, "monitor": monitor_count, "db_path": db_path}
    except Exception:
        connection.rollback()
        connection.close()
        raise


def sync_trade_history(db_path=None, ea_log=None, monitor_log=None):
    resolved_ea_log, resolved_monitor_log, resolved_db = resolve_default_paths()
    if db_path is None:
        db_path = resolved_db
    if ea_log is None:
        ea_log = resolved_ea_log
    if monitor_log is None:
        monitor_log = resolved_monitor_log
    connection = ensure_db(db_path)
    try:
        ea_count = import_log(connection, ea_log, "ea")
        monitor_count = import_log(connection, monitor_log, "monitor")
        return connection, {"ea": ea_count, "monitor": monitor_count, "db_path": db_path}
    except Exception:
        connection.close()
        raise


def signal_rows(connection, limit=200):
    return [dict(row) for row in connection.execute(
        "SELECT * FROM signals ORDER BY updated_at DESC LIMIT ?", (limit,)
    ).fetchall()]


def trade_rows(connection):
    return [dict(row) for row in connection.execute(
        "SELECT * FROM trades ORDER BY updated_at DESC", 
    ).fetchall()]
