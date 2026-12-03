"""Append-only audit log (SQLite, stdlib only): every recommendation and every human decision."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS recommendations (
    id TEXT PRIMARY KEY, ts REAL, domain TEXT, event TEXT, profile TEXT,
    recommended_plan TEXT, incumbent_plan TEXT, report TEXT, explanation TEXT, facts TEXT
);
CREATE TABLE IF NOT EXISTS plans (
    rec_id TEXT, plan_id TEXT, source TEXT, plan TEXT, violations TEXT, score REAL,
    PRIMARY KEY (rec_id, plan_id)
);
CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY, ts REAL, rec_id TEXT, decision TEXT, plan_id TEXT,
    user TEXT, reason TEXT, edited_plan TEXT
);
"""


class AuditLog:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)

    def log_recommendation(self, domain: str, rec: Any) -> str:
        rid = rec.id
        self.db.execute(
            "INSERT INTO recommendations VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                rid, time.time(), domain, json.dumps(rec.event.to_dict() if rec.event else None, default=str),
                rec.profile, rec.selection.recommended_id, rec.incumbent_id,
                json.dumps(rec.report.to_dict(), default=str), rec.explanation.text,
                json.dumps(rec.explanation.facts, default=str),
            ),
        )
        for p in rec.candidates:
            self.db.execute(
                "INSERT INTO plans VALUES (?,?,?,?,?,?)",
                (rid, p.id, p.source, p.to_json(),
                 json.dumps([v.to_dict() for v in rec.violations.get(p.id, [])]), rec.scores.get(p.id)),
            )
        self.db.commit()
        return rid

    def log_decision(self, rec_id: str, decision: str, plan_id: str | None, user: str, reason: str,
                     edited_plan: str | None = None) -> str:
        did = uuid.uuid4().hex[:12]
        self.db.execute(
            "INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?)",
            (did, time.time(), rec_id, decision, plan_id, user, reason, edited_plan),
        )
        self.db.commit()
        return did

    def decisions(self) -> list[dict[str, Any]]:
        cur = self.db.execute("SELECT id, ts, rec_id, decision, plan_id, user, reason FROM decisions ORDER BY ts")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]

    def recommendations(self) -> list[dict[str, Any]]:
        cur = self.db.execute(
            "SELECT id, ts, domain, profile, recommended_plan, incumbent_plan FROM recommendations ORDER BY ts"
        )
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
