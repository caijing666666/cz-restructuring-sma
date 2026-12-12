from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", OUTPUTS / "restructuring-site" / "data"))
TEXT_DIR = Path(os.environ.get("RESTRUCTURING_TEXT_DIR", ROOT / "work" / "cache" / "restructuring_text"))
DB_PATH = Path(os.environ.get("RESEARCH_DB_PATH", ROOT / ".local" / "research.db"))
SCHEMA_VERSION = 2
EXTRACTOR_VERSION = "evidence-linked-v2"
REVIEW_DECISIONS = {"已核验", "需修正", "继续观察"}

EVIDENCE_FIELDS = (
    "investors", "capital_price", "capital_ratio", "debt_reduction",
    "creditor_meeting", "court_progress",
)
TERM_UNITS = {
    "investment_prices": "CNY/share",
    "market_reference_prices": "CNY/share",
    "capital_ratio_per_10": "shares/10_shares",
    "lockup_months": "months",
    "pre_shares": "shares",
    "post_shares": "shares",
    "money_amounts": "CNY",
    "max_price_discount": "ratio",
    "original_holder_dilution": "ratio",
}


SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ingestion_runs (
  run_id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL,
  finished_at TEXT, status TEXT NOT NULL, source_version TEXT NOT NULL,
  counts_json TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS projects (
  project_id TEXT PRIMARY KEY, ts_code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  listed_company_subject INTEGER NOT NULL DEFAULT 1, current_stage TEXT NOT NULL,
  first_event_date TEXT, last_event_date TEXT, status TEXT NOT NULL,
  current_score INTEGER, score_as_of TEXT, active INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
  ann_date TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  stage TEXT NOT NULL, is_terminal INTEGER NOT NULL DEFAULT 0,
  is_self_subject INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(project_id, url)
);
CREATE INDEX IF NOT EXISTS idx_events_project_date ON events(project_id, ann_date);
CREATE TABLE IF NOT EXISTS documents (
  document_id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(event_id),
  pdf_url TEXT NOT NULL DEFAULT '', parse_status TEXT NOT NULL,
  text_chars INTEGER NOT NULL DEFAULT 0, text_sha256 TEXT,
  parsed_at TEXT, active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS evidence_facts (
  fact_id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id TEXT NOT NULL REFERENCES documents(document_id),
  fact_type TEXT NOT NULL, fact_value TEXT NOT NULL,
  evidence_text TEXT NOT NULL, evidence_source TEXT NOT NULL,
  extractor_version TEXT NOT NULL, extracted_at TEXT NOT NULL,
  UNIQUE(document_id, fact_type, fact_value, evidence_source)
);
CREATE INDEX IF NOT EXISTS idx_facts_type ON evidence_facts(fact_type);
CREATE TABLE IF NOT EXISTS parties (
  party_id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL REFERENCES projects(project_id),
  name TEXT NOT NULL, party_role TEXT NOT NULL, party_type TEXT NOT NULL,
  source_document_id TEXT REFERENCES documents(document_id),
  extracted_at TEXT NOT NULL,
  UNIQUE(project_id, name, party_role, source_document_id)
);
CREATE TABLE IF NOT EXISTS terms (
  term_id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL REFERENCES projects(project_id),
  source_document_id TEXT NOT NULL REFERENCES documents(document_id),
  term_type TEXT NOT NULL, value_numeric REAL, value_text TEXT NOT NULL,
  unit TEXT NOT NULL, pairing_rule TEXT NOT NULL DEFAULT 'single_field',
  extracted_at TEXT NOT NULL,
  UNIQUE(project_id, source_document_id, term_type, value_text)
);
CREATE INDEX IF NOT EXISTS idx_terms_project_type ON terms(project_id, term_type);
CREATE TABLE IF NOT EXISTS score_runs (
  score_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL REFERENCES projects(project_id),
  model_version TEXT NOT NULL, score INTEGER NOT NULL, stage TEXT NOT NULL,
  components_json TEXT NOT NULL, risks_json TEXT NOT NULL,
  research_status TEXT NOT NULL, score_as_of TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(project_id, model_version, score_as_of)
);
CREATE TABLE IF NOT EXISTS reviews (
  review_id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL REFERENCES projects(project_id),
  fact_id INTEGER REFERENCES evidence_facts(fact_id),
  task_id TEXT,
  decision TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', reviewer TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def project_id(ts_code: str) -> str:
    return f"cn-listed:{str(ts_code).upper()}"


def migrate_schema(db: sqlite3.Connection) -> None:
    """Apply small, forward-only migrations without rebuilding the research store."""
    review_columns = {row[1] for row in db.execute("PRAGMA table_info(reviews)")}
    if "task_id" not in review_columns:
        db.execute("ALTER TABLE reviews ADD COLUMN task_id TEXT")
    existing_index = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_reviews_task_id'"
    ).fetchone()
    if existing_index and " WHERE " in str(existing_index[0]).upper():
        db.execute("DROP INDEX idx_reviews_task_id")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_reviews_task_id ON reviews(task_id)")
    db.execute(
        "INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(?,?)",
        (SCHEMA_VERSION, now_text()),
    )


def stable_event_id(row: pd.Series) -> str:
    announcement_id = str(row.get("announcement_id", "") or "").strip()
    if announcement_id and announcement_id.lower() != "nan":
        return f"cninfo:{announcement_id}"
    return "url:" + hashlib.sha256(str(row.get("url", "")).encode("utf-8")).hexdigest()[:24]


def json_list(value) -> list:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return []
    try:
        parsed = json.loads(str(value))
        return parsed if isinstance(parsed, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def text_sha256(document_id: str, text_dir: Path) -> str | None:
    raw_id = document_id.removeprefix("cninfo:")
    path = text_dir / f"{raw_id}.txt"
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = Path(path or DB_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(target)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=5000")
    db.executescript(SCHEMA)
    migrate_schema(db)
    return db


def save_review(
    db: sqlite3.Connection,
    task_id: str,
    ts_code: str,
    decision: str,
    note: str = "",
    reviewer: str = "网页复核",
) -> dict:
    task_id = str(task_id).strip()
    code = str(ts_code).strip().upper()
    decision = str(decision).strip()
    note = str(note).strip()[:500]
    reviewer = str(reviewer).strip()[:40] or "网页复核"
    if len(task_id) < 8 or len(task_id) > 64 or decision not in REVIEW_DECISIONS:
        raise ValueError("invalid review")
    project = db.execute("SELECT project_id FROM projects WHERE ts_code=?", (code,)).fetchone()
    if not project:
        raise LookupError(f"project not found: {code}")
    timestamp = now_text()
    db.execute(
        """INSERT INTO reviews(project_id,task_id,decision,note,reviewer,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET
        project_id=excluded.project_id,decision=excluded.decision,note=excluded.note,
        reviewer=excluded.reviewer,updated_at=excluded.updated_at""",
        (project["project_id"], task_id, decision, note, reviewer, timestamp, timestamp),
    )
    row = db.execute(
        """SELECT r.task_id,p.ts_code,r.decision,r.note,r.reviewer,r.created_at,r.updated_at
        FROM reviews r JOIN projects p ON p.project_id=r.project_id WHERE r.task_id=?""",
        (task_id,),
    ).fetchone()
    return dict(row)


def review_statuses(db: sqlite3.Connection) -> dict[str, dict]:
    rows = db.execute(
        """SELECT r.task_id,p.ts_code,r.decision,r.note,r.reviewer,r.created_at,r.updated_at
        FROM reviews r JOIN projects p ON p.project_id=r.project_id
        WHERE r.task_id IS NOT NULL ORDER BY r.updated_at DESC"""
    )
    return {row["task_id"]: dict(row) for row in rows}


def upsert_project(db: sqlite3.Connection, code: str, name: str, stage: str, ann_date: str) -> str:
    pid = project_id(code)
    status = "failed" if stage == "99_failure" else "completed" if stage in {"10_execution", "11_risk_removed"} else "active"
    db.execute(
        """INSERT INTO projects(project_id,ts_code,name,current_stage,first_event_date,last_event_date,status,updated_at)
        VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET
        name=excluded.name,
        first_event_date=CASE WHEN projects.first_event_date IS NULL OR excluded.first_event_date<projects.first_event_date THEN excluded.first_event_date ELSE projects.first_event_date END,
        last_event_date=CASE WHEN projects.last_event_date IS NULL OR excluded.last_event_date>projects.last_event_date THEN excluded.last_event_date ELSE projects.last_event_date END,
        current_stage=CASE WHEN projects.last_event_date IS NULL OR excluded.last_event_date>=projects.last_event_date THEN excluded.current_stage ELSE projects.current_stage END,
        status=CASE WHEN projects.last_event_date IS NULL OR excluded.last_event_date>=projects.last_event_date THEN excluded.status ELSE projects.status END,
        active=1,updated_at=excluded.updated_at""",
        (pid, code, name, stage, ann_date, ann_date, status, now_text()),
    )
    return pid


def ingest_evidence(db: sqlite3.Connection, evidence: pd.DataFrame, text_dir: Path) -> dict[str, str]:
    document_ids = {}
    for _, row in evidence.sort_values(["ann_date", "ts_code"]).iterrows():
        ann_date = str(row.get("ann_date", ""))
        stage = str(row.get("stage", "other"))
        pid = upsert_project(db, str(row["ts_code"]), str(row["name"]), stage, ann_date)
        event_id = stable_event_id(row)
        url = str(row.get("url", ""))
        db.execute(
            """INSERT INTO events(event_id,project_id,ann_date,title,url,stage,is_terminal)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(event_id) DO UPDATE SET
            project_id=excluded.project_id,ann_date=excluded.ann_date,title=excluded.title,url=excluded.url,
            stage=excluded.stage,is_terminal=excluded.is_terminal,is_self_subject=1,active=1""",
            (event_id, pid, ann_date, str(row.get("title", "")), url, stage, int(stage == "99_failure")),
        )
        document_id = event_id
        document_ids[str(row.get("announcement_id", ""))] = document_id
        db.execute(
            """INSERT INTO documents(document_id,event_id,pdf_url,parse_status,text_chars,text_sha256,parsed_at)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET
            event_id=excluded.event_id,pdf_url=excluded.pdf_url,parse_status=excluded.parse_status,
            text_chars=excluded.text_chars,text_sha256=excluded.text_sha256,parsed_at=excluded.parsed_at,active=1""",
            (
                document_id, event_id, str(row.get("pdf_url", "")), str(row.get("parse_status", "unknown")),
                int(float(row.get("text_chars", 0) or 0)), text_sha256(document_id, text_dir), now_text(),
            ),
        )
        for field in EVIDENCE_FIELDS:
            for value in json_list(row.get(field)):
                db.execute(
                    """INSERT OR IGNORE INTO evidence_facts
                    (document_id,fact_type,fact_value,evidence_text,evidence_source,extractor_version,extracted_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    (document_id, field, str(value), str(value), "document", EXTRACTOR_VERSION, now_text()),
                )
        for risk in json_list(row.get("risks")):
            if not isinstance(risk, dict):
                continue
            db.execute(
                """INSERT OR IGNORE INTO evidence_facts
                (document_id,fact_type,fact_value,evidence_text,evidence_source,extractor_version,extracted_at)
                VALUES(?,?,?,?,?,?,?)""",
                (
                    document_id, "terminal_risk", str(risk.get("label", "")), str(risk.get("evidence", "")),
                    str(risk.get("source", "document")), EXTRACTOR_VERSION, now_text(),
                ),
            )
    return document_ids


def ingest_intelligence(db: sqlite3.Connection, payload: dict) -> None:
    model = str(payload.get("model_version", "unknown"))
    for item in payload.get("opportunities", []):
        pid = project_id(item["ts_code"])
        score_as_of = str(item.get("score_as_of") or item.get("latest_date") or "")
        project_stage = str(item.get("lifecycle", {}).get("current_stage") or item["stage"])
        db.execute(
            """UPDATE projects SET name=?,current_stage=?,current_score=?,score_as_of=?,last_event_date=?,
            status=?,active=1,updated_at=? WHERE project_id=?""",
            (
                item["name"], project_stage, int(item["score"]), score_as_of, str(item.get("latest_date", "")),
                "failed" if project_stage == "99_failure" else "completed" if project_stage in {"10_execution", "11_risk_removed"} else "active",
                now_text(), pid,
            ),
        )
        db.execute(
            """INSERT INTO score_runs(project_id,model_version,score,stage,components_json,risks_json,research_status,score_as_of,created_at)
            VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,model_version,score_as_of) DO UPDATE SET
            score=excluded.score,stage=excluded.stage,components_json=excluded.components_json,
            risks_json=excluded.risks_json,research_status=excluded.research_status,created_at=excluded.created_at""",
            (
                pid, model, int(item["score"]), item["stage"], json.dumps(item.get("components", {}), ensure_ascii=False),
                json.dumps(item.get("risks", []), ensure_ascii=False), item.get("action", ""), score_as_of, now_text(),
            ),
        )


def evidence_source_for(company: dict, field: str, value) -> str | None:
    for record in company.get("field_evidence", {}).get(field, []):
        if value in record.get("values", []):
            return str(record.get("announcement_id", ""))
    return None


def ingest_terms(db: sqlite3.Connection, payload: dict, document_ids: dict[str, str]) -> None:
    for company in payload.get("companies", []):
        pid = project_id(company["ts_code"])
        for name in company.get("investor_names", []):
            aid = evidence_source_for(company, "investor_names", name)
            document_id = document_ids.get(str(aid)) if aid else None
            party_type = " / ".join(company.get("investor_types", [])) or "待核验"
            db.execute(
                """INSERT OR IGNORE INTO parties(project_id,name,party_role,party_type,source_document_id,extracted_at)
                VALUES(?,?,?,?,?,?)""",
                (pid, str(name), "restructuring_investor", party_type, document_id, now_text()),
            )
        for field, unit in TERM_UNITS.items():
            values = company.get(field)
            if values is None:
                continue
            values = values if isinstance(values, list) else [values]
            for value in values:
                if value is None:
                    continue
                aid = evidence_source_for(company, field, value)
                if not aid and field in {"max_price_discount", "original_holder_dilution"}:
                    source = company.get("calculation_sources", {}).get(field) or {}
                    aid = source.get("announcement_id")
                document_id = document_ids.get(str(aid)) if aid else None
                if not document_id:
                    continue
                numeric = float(value) if isinstance(value, (int, float)) else None
                pairing_rule = "same_document" if field in {"max_price_discount", "original_holder_dilution"} else "single_field"
                db.execute(
                    """INSERT OR IGNORE INTO terms
                    (project_id,source_document_id,term_type,value_numeric,value_text,unit,pairing_rule,extracted_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (pid, document_id, field, numeric, str(value), unit, pairing_rule, now_text()),
                )


def store_summary(db: sqlite3.Connection) -> dict:
    foreign_key_errors = [list(row) for row in db.execute("PRAGMA foreign_key_check").fetchall()]
    quick_check = db.execute("PRAGMA quick_check").fetchone()[0]
    stages = {row[0]: row[1] for row in db.execute("SELECT current_stage,COUNT(*) FROM projects WHERE active=1 GROUP BY current_stage")}
    return {
        "generated_at": now_text(),
        "schema_version": SCHEMA_VERSION,
        "integrity": {"quick_check": quick_check, "foreign_key_errors": foreign_key_errors},
        "counts": {
            "projects": db.execute("SELECT COUNT(*) FROM projects WHERE active=1").fetchone()[0],
            "events": db.execute("SELECT COUNT(*) FROM events WHERE active=1").fetchone()[0],
            "documents": db.execute("SELECT COUNT(*) FROM documents WHERE active=1").fetchone()[0],
            "evidence_facts": db.execute("SELECT COUNT(*) FROM evidence_facts f JOIN documents d ON d.document_id=f.document_id WHERE d.active=1").fetchone()[0],
            "parties": db.execute("SELECT COUNT(*) FROM parties p JOIN projects r ON r.project_id=p.project_id WHERE r.active=1").fetchone()[0],
            "terms": db.execute("SELECT COUNT(*) FROM terms t JOIN projects r ON r.project_id=t.project_id WHERE r.active=1").fetchone()[0],
            "reviews": db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0],
            "score_runs": db.execute("SELECT COUNT(*) FROM score_runs s JOIN projects r ON r.project_id=s.project_id WHERE r.active=1").fetchone()[0],
        },
        "stages": stages,
    }


def atomic_summary(payload: dict, path: Path | None = None) -> None:
    target = Path(path or (SITE_DATA / "research_store_summary.json"))
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)


def sync(db_path: Path | None = None, outputs: Path = OUTPUTS, text_dir: Path = TEXT_DIR, summary_path: Path | None = None) -> dict:
    evidence_path = outputs / "restructuring_pdf_evidence.csv"
    intelligence_path = outputs / "restructuring-site" / "data" / "intelligence.json"
    terms_path = outputs / "restructuring-site" / "data" / "restructuring_terms.json"
    evidence = pd.read_csv(evidence_path, dtype={"ann_date": str, "announcement_id": str})
    intelligence = json.loads(intelligence_path.read_text(encoding="utf-8"))
    terms_payload = json.loads(terms_path.read_text(encoding="utf-8"))
    with connect(db_path) as db:
        started = now_text()
        cursor = db.execute(
            "INSERT INTO ingestion_runs(started_at,status,source_version) VALUES(?,?,?)",
            (started, "running", str(intelligence.get("model_version", "unknown"))),
        )
        run_id = cursor.lastrowid
        try:
            db.execute("UPDATE projects SET active=0")
            db.execute("UPDATE events SET active=0")
            db.execute("UPDATE documents SET active=0")
            db.execute("DELETE FROM evidence_facts")
            db.execute("DELETE FROM parties")
            db.execute("DELETE FROM terms")
            document_ids = ingest_evidence(db, evidence, text_dir)
            ingest_intelligence(db, intelligence)
            ingest_terms(db, terms_payload, document_ids)
            summary = store_summary(db)
            if summary["integrity"]["quick_check"] != "ok" or summary["integrity"]["foreign_key_errors"]:
                raise RuntimeError(f"research store integrity failed: {summary['integrity']}")
            db.execute(
                "UPDATE ingestion_runs SET finished_at=?,status='ok',counts_json=? WHERE run_id=?",
                (now_text(), json.dumps(summary["counts"], ensure_ascii=False), run_id),
            )
        except Exception as exc:
            db.execute(
                "UPDATE ingestion_runs SET finished_at=?,status='error',error=? WHERE run_id=?",
                (now_text(), f"{type(exc).__name__}: {exc}"[:500], run_id),
            )
            raise
    atomic_summary(summary, summary_path)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Synchronize the evidence-linked restructuring research store")
    parser.add_argument("command", choices=("sync", "check", "summary"), nargs="?", default="sync")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--summary-path", type=Path)
    args = parser.parse_args()
    if args.command == "sync":
        payload = sync(args.db, summary_path=args.summary_path)
    else:
        with connect(args.db) as db:
            payload = store_summary(db)
        if args.command == "summary":
            atomic_summary(payload, args.summary_path)
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
