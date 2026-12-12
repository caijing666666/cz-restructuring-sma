from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path


DATA_DIR = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-site/data"))
DB_PATH = Path(os.environ.get("LEARNING_DB_PATH", "/var/lib/restructuring-agent/learning.db"))
STRATEGY_VERSION = "lifecycle-research-v4-qfq"
PRICE_SCHEMA_VERSION = "qfq-daily-ohlc-v1"
HORIZONS = (5, 20, 60)


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS strategy_versions (
  version TEXT PRIMARY KEY, created_at TEXT NOT NULL, description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, generated_at TEXT NOT NULL, strategy_version TEXT NOT NULL,
  signal_count INTEGER NOT NULL, error_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS signal_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, generated_at TEXT NOT NULL,
  ts_code TEXT NOT NULL, name TEXT NOT NULL, stage TEXT NOT NULL, signal TEXT NOT NULL,
  certainty_score REAL NOT NULL, odds_score REAL NOT NULL, price REAL NOT NULL,
  reason TEXT NOT NULL, metrics_json TEXT NOT NULL, UNIQUE(run_id, ts_code)
);
CREATE INDEX IF NOT EXISTS idx_snapshots_code_time ON signal_snapshots(ts_code, generated_at);
CREATE TABLE IF NOT EXISTS price_observations (
  ts_code TEXT NOT NULL, trade_date TEXT NOT NULL, price REAL NOT NULL, high REAL NOT NULL,
  low REAL NOT NULL, observed_at TEXT NOT NULL, PRIMARY KEY(ts_code, trade_date)
);
CREATE TABLE IF NOT EXISTS positions (
  ts_code TEXT PRIMARY KEY, name TEXT NOT NULL, weight REAL NOT NULL, avg_price REAL NOT NULL,
  opened_at TEXT NOT NULL, updated_at TEXT NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT, snapshot_id INTEGER NOT NULL, ts_code TEXT NOT NULL,
  name TEXT NOT NULL, action TEXT NOT NULL, signal TEXT NOT NULL, price REAL NOT NULL,
  weight_delta REAL NOT NULL, weight_after REAL NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(snapshot_id, action)
);
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, snapshot_id INTEGER NOT NULL, ts_code TEXT NOT NULL,
  decision TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
  UNIQUE(snapshot_id)
);
CREATE TABLE IF NOT EXISTS outcomes (
  snapshot_id INTEGER NOT NULL, horizon INTEGER NOT NULL, evaluated_at TEXT NOT NULL,
  end_price REAL NOT NULL, return_rate REAL NOT NULL, max_drawdown REAL NOT NULL,
  PRIMARY KEY(snapshot_id, horizon)
);
CREATE TABLE IF NOT EXISTS price_observations_v2 (
  ts_code TEXT NOT NULL, trade_date TEXT NOT NULL, close REAL NOT NULL,
  daily_high REAL NOT NULL, daily_low REAL NOT NULL, observed_at TEXT NOT NULL,
  data_version TEXT NOT NULL, PRIMARY KEY(ts_code, trade_date, data_version)
);
CREATE TABLE IF NOT EXISTS research_outcomes (
  snapshot_id INTEGER NOT NULL, horizon INTEGER NOT NULL, evaluated_at TEXT NOT NULL,
  end_price REAL NOT NULL, return_rate REAL NOT NULL, max_drawdown REAL NOT NULL,
  data_version TEXT NOT NULL, PRIMARY KEY(snapshot_id, horizon, data_version)
);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    db.executescript(SCHEMA)
    db.execute(
        "INSERT OR IGNORE INTO strategy_versions(version,created_at,description) VALUES(?,?,?)",
        (STRATEGY_VERSION, datetime.now().isoformat(timespec="seconds"), "公开证据、程序确定性、前复权价格位置与流动性四轴研究优先级"),
    )
    return db


def load_timing() -> dict:
    return json.loads((DATA_DIR / "timing_signals.json").read_text(encoding="utf-8"))


def insert_run(db: sqlite3.Connection, timing: dict) -> str:
    generated_at = timing["generated_at"]
    run_id = generated_at.replace("-", "").replace(":", "").replace(" ", "T")
    db.execute(
        "INSERT OR IGNORE INTO runs VALUES(?,?,?,?,?)",
        (run_id, generated_at, timing.get("model", STRATEGY_VERSION), len(timing.get("signals", [])), len(timing.get("errors", []))),
    )
    for signal in timing.get("signals", []):
        m = signal["metrics"]
        db.execute(
            """INSERT OR IGNORE INTO signal_snapshots
            (run_id,generated_at,ts_code,name,stage,signal,certainty_score,odds_score,price,reason,metrics_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, generated_at, signal["ts_code"], signal["name"], signal["stage"], signal["signal"],
             signal["certainty_score"], signal["odds_score"], m["close"], signal["reason"], json.dumps(m, ensure_ascii=False)),
        )
        db.execute(
            """INSERT INTO price_observations_v2(ts_code,trade_date,close,daily_high,daily_low,observed_at,data_version)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(ts_code,trade_date,data_version) DO UPDATE SET
            close=excluded.close,daily_high=max(daily_high,excluded.daily_high),
            daily_low=min(daily_low,excluded.daily_low),observed_at=excluded.observed_at""",
            (signal["ts_code"], m["trade_date"], m["close"], m.get("high", m["close"]), m.get("low", m["close"]), generated_at, PRICE_SCHEMA_VERSION),
        )
    return run_id


def evaluate_outcomes(db: sqlite3.Connection) -> int:
    created = 0
    snapshots = db.execute(
        """SELECT s.* FROM signal_snapshots s JOIN runs r ON r.run_id=s.run_id
        WHERE r.strategy_version=? ORDER BY s.id""",
        (STRATEGY_VERSION,),
    ).fetchall()
    for row in snapshots:
        observations = db.execute(
            "SELECT * FROM price_observations_v2 WHERE ts_code=? AND trade_date>? AND data_version=? ORDER BY trade_date",
            (row["ts_code"], row["generated_at"][:10].replace("-", ""), PRICE_SCHEMA_VERSION),
        ).fetchall()
        for horizon in HORIZONS:
            if len(observations) < horizon:
                continue
            exists = db.execute("SELECT 1 FROM research_outcomes WHERE snapshot_id=? AND horizon=? AND data_version=?", (row["id"], horizon, PRICE_SCHEMA_VERSION)).fetchone()
            if exists:
                continue
            window = observations[:horizon]
            end_price = float(window[-1]["close"])
            lows = [float(x["daily_low"]) for x in window]
            ret = end_price / float(row["price"]) - 1
            max_dd = min(lows) / float(row["price"]) - 1
            db.execute("INSERT INTO research_outcomes VALUES(?,?,?,?,?,?,?)", (row["id"], horizon, datetime.now().isoformat(timespec="seconds"), end_price, ret, max_dd, PRICE_SCHEMA_VERSION))
            created += 1
    return created


def export_summary(db: sqlite3.Connection) -> dict:
    snapshots = [dict(x) for x in db.execute(
        """SELECT s.id,s.generated_at,s.ts_code,s.name,s.stage,s.signal,s.certainty_score,s.odds_score,s.price,s.reason,
        COALESCE(f.decision,'') feedback_decision,COALESCE(f.note,'') feedback_note
        FROM signal_snapshots s LEFT JOIN feedback f ON f.snapshot_id=s.id
        WHERE s.run_id=(SELECT run_id FROM runs WHERE strategy_version=? ORDER BY generated_at DESC LIMIT 1)
        ORDER BY CASE s.signal WHEN '高优先研究' THEN 1 WHEN '次优先研究' THEN 2 WHEN '否决风险' THEN 3 WHEN '结果期风险' THEN 4 WHEN '价格风险' THEN 5 ELSE 6 END,
        s.certainty_score DESC LIMIT 40""",
        (STRATEGY_VERSION,),
    ).fetchall()]
    stats = [dict(x) for x in db.execute(
        """SELECT s.signal,o.horizon,COUNT(*) sample,AVG(o.return_rate) avg_return,
        AVG(CASE WHEN o.return_rate>0 THEN 1.0 ELSE 0 END) win_rate,AVG(o.max_drawdown) avg_drawdown
        FROM research_outcomes o JOIN signal_snapshots s ON s.id=o.snapshot_id
        JOIN runs r ON r.run_id=s.run_id
        WHERE o.data_version=? AND r.strategy_version=? GROUP BY s.signal,o.horizon""",
        (PRICE_SCHEMA_VERSION, STRATEGY_VERSION),
    ).fetchall()]
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "strategy_version": STRATEGY_VERSION,
        "price_schema_version": PRICE_SCHEMA_VERSION,
        "latest_snapshots": snapshots, "performance": stats,
        "counts": {
            "runs": db.execute("SELECT COUNT(*) FROM runs WHERE strategy_version=?", (STRATEGY_VERSION,)).fetchone()[0],
            "snapshots": db.execute("SELECT COUNT(*) FROM signal_snapshots s JOIN runs r ON r.run_id=s.run_id WHERE r.strategy_version=?", (STRATEGY_VERSION,)).fetchone()[0],
            "feedback": db.execute("SELECT COUNT(*) FROM feedback").fetchone()[0],
            "outcomes": db.execute("SELECT COUNT(*) FROM research_outcomes WHERE data_version=?", (PRICE_SCHEMA_VERSION,)).fetchone()[0],
        },
        "legacy_simulation": {
            "open_positions": db.execute("SELECT COUNT(*) FROM positions WHERE status='open'").fetchone()[0],
            "paper_trades": db.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0],
            "old_snapshots": db.execute("SELECT COUNT(*) FROM signal_snapshots s JOIN runs r ON r.run_id=s.run_id WHERE r.strategy_version<>?", (STRATEGY_VERSION,)).fetchone()[0],
            "excluded_from_current_metrics": True,
        },
        "guardrails": {"mode": "research_only", "automatic_trade_actions": False, "target_weights": False},
    }


def atomic_json(path: Path, payload: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main() -> None:
    timing = load_timing()
    with connect() as db:
        eligible = bool(timing.get("data_quality", {}).get("learning_eligible"))
        run_id = insert_run(db, timing) if eligible else None
        outcomes = evaluate_outcomes(db) if eligible else 0
        summary = export_summary(db)
        summary["data_quality"] = {
            "learning_eligible": eligible,
            "reason": timing.get("data_quality", {}).get("reason", "") if not eligible else "",
        }
    atomic_json(DATA_DIR / "learning_summary.json", summary)
    print(json.dumps({"run_id": run_id, "outcomes": outcomes, "counts": summary["counts"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
