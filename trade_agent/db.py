"""SQLite persistence layer for leads, drafts, messages, and search runs."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format (seconds precision)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def future_utc_iso(days: int) -> str:
    """Return UTC timestamp N days in the future."""
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat()


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS search_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query TEXT NOT NULL,
    location TEXT DEFAULT '',
    gl TEXT DEFAULT '',
    hl TEXT DEFAULT 'en',
    pages INTEGER DEFAULT 1,
    results_count INTEGER DEFAULT 0,
    created_count INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL UNIQUE,
    place_id TEXT DEFAULT '',
    cid TEXT DEFAULT '',
    name TEXT NOT NULL,
    category TEXT DEFAULT '',
    address TEXT DEFAULT '',
    country TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    website TEXT DEFAULT '',
    rating REAL,
    reviews_count INTEGER,
    search_query TEXT DEFAULT '',
    search_run_id INTEGER REFERENCES search_runs(id) ON DELETE SET NULL,
    raw_maps_json TEXT DEFAULT '{}',

    crawl_status TEXT NOT NULL DEFAULT 'pending',
    crawl_error TEXT DEFAULT '',
    site_title TEXT DEFAULT '',
    site_description TEXT DEFAULT '',
    site_summary TEXT DEFAULT '',
    pages_crawled INTEGER DEFAULT 0,
    emails_json TEXT DEFAULT '[]',
    selected_email TEXT DEFAULT '',

    ai_status TEXT NOT NULL DEFAULT 'pending',
    ai_error TEXT DEFAULT '',
    business_type TEXT DEFAULT '',
    match_score INTEGER,
    match_reason TEXT DEFAULT '',
    personalization_hooks TEXT DEFAULT '[]',
    ai_raw_json TEXT DEFAULT '{}',

    stage TEXT NOT NULL DEFAULT 'new',
    followup_count INTEGER NOT NULL DEFAULT 0,
    last_contacted_at TEXT DEFAULT '',
    next_followup_at TEXT DEFAULT '',
    last_replied_at TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_leads_stage ON leads(stage);
CREATE INDEX IF NOT EXISTS idx_leads_score ON leads(match_score);
CREATE INDEX IF NOT EXISTS idx_leads_selected_email ON leads(selected_email);

CREATE TABLE IF NOT EXISTS email_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    step_number INTEGER NOT NULL DEFAULT 1,
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review',
    message_id TEXT DEFAULT '',
    in_reply_to TEXT DEFAULT '',
    references_header TEXT DEFAULT '',
    gmail_draft_uid TEXT DEFAULT '',
    gmail_synced_at TEXT DEFAULT '',
    sent_at TEXT DEFAULT '',
    error_message TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drafts_status ON email_drafts(status);
CREATE INDEX IF NOT EXISTS idx_drafts_lead_id ON email_drafts(lead_id);

CREATE TABLE IF NOT EXISTS email_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    direction TEXT NOT NULL,
    message_id TEXT DEFAULT '',
    in_reply_to TEXT DEFAULT '',
    references_header TEXT DEFAULT '',
    from_email TEXT DEFAULT '',
    to_email TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    snippet TEXT DEFAULT '',
    body_text TEXT DEFAULT '',
    received_or_sent_at TEXT NOT NULL,
    raw_uid TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_lead_id ON email_messages(lead_id);
CREATE INDEX IF NOT EXISTS idx_messages_msg_id ON email_messages(message_id);
"""


class Database:
    """Thin SQLite repository managing leads, drafts, and email tracking."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return dict(row)

    # --- Search runs ---

    def create_search_run(
        self, query: str, location: str, gl: str, hl: str, pages: int
    ) -> int:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO search_runs (query, location, gl, hl, pages, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (query, location, gl, hl, pages, now),
            )
            return int(cur.lastrowid)

    def finish_search_run(self, run_id: int, results_count: int, created_count: int) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE search_runs SET results_count = ?, created_count = ? WHERE id = ?
                """,
                (results_count, created_count, run_id),
            )

    def list_search_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM search_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Leads ---

    def upsert_lead(self, lead_data: dict[str, Any]) -> tuple[int, bool]:
        """Insert lead if dedup_key is unseen; otherwise update missing basic fields."""
        now = utc_now_iso()
        dedup_key = lead_data["dedup_key"]
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id, website, phone, category FROM leads WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE leads
                    SET website = COALESCE(NULLIF(website, ''), ?),
                        phone = COALESCE(NULLIF(phone, ''), ?),
                        category = COALESCE(NULLIF(category, ''), ?),
                        rating = COALESCE(rating, ?),
                        reviews_count = COALESCE(reviews_count, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        lead_data.get("website", ""),
                        lead_data.get("phone", ""),
                        lead_data.get("category", ""),
                        lead_data.get("rating"),
                        lead_data.get("reviews_count"),
                        now,
                        existing["id"],
                    ),
                )
                return int(existing["id"]), False

            cur = conn.execute(
                """
                INSERT INTO leads (
                    dedup_key, place_id, cid, name, category, address, country,
                    phone, website, rating, reviews_count, search_query, search_run_id,
                    raw_maps_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dedup_key,
                    lead_data.get("place_id", ""),
                    lead_data.get("cid", ""),
                    lead_data["name"],
                    lead_data.get("category", ""),
                    lead_data.get("address", ""),
                    lead_data.get("country", ""),
                    lead_data.get("phone", ""),
                    lead_data.get("website", ""),
                    lead_data.get("rating"),
                    lead_data.get("reviews_count"),
                    lead_data.get("search_query", ""),
                    lead_data.get("search_run_id"),
                    json.dumps(lead_data.get("raw_maps", {}), ensure_ascii=False),
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid), True

    def get_lead(self, lead_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            return self._row_to_dict(row)

    def list_leads(
        self,
        stage: str | None = None,
        min_score: int | None = None,
        search: str | None = None,
        has_email: bool | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if stage:
            clauses.append("stage = ?")
            params.append(stage)
        if min_score is not None:
            clauses.append("match_score >= ?")
            params.append(min_score)
        if search:
            clauses.append("(name LIKE ? OR category LIKE ? OR address LIKE ? OR selected_email LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like, like])
        if has_email is True:
            clauses.append("selected_email != ''")
        elif has_email is False:
            clauses.append("selected_email = ''")

        sql = (
            f"SELECT * FROM leads WHERE {' AND '.join(clauses)} "
            "ORDER BY COALESCE(match_score, -1) DESC, id DESC LIMIT ?"
        )
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def get_leads_for_enrichment(self, limit: int = 20, force: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if force:
                rows = conn.execute(
                    "SELECT * FROM leads ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM leads
                    WHERE crawl_status = 'pending' OR ai_status = 'pending'
                    ORDER BY id ASC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def update_lead_crawl(
        self,
        lead_id: int,
        *,
        crawl_status: str,
        crawl_error: str = "",
        site_title: str = "",
        site_description: str = "",
        site_summary: str = "",
        pages_crawled: int = 0,
        emails: list[dict[str, Any]] | None = None,
        selected_email: str = "",
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE leads
                SET crawl_status = ?,
                    crawl_error = ?,
                    site_title = ?,
                    site_description = ?,
                    site_summary = ?,
                    pages_crawled = ?,
                    emails_json = ?,
                    selected_email = COALESCE(NULLIF(selected_email, ''), ?),
                    stage = CASE WHEN stage = 'new' THEN 'enriched' ELSE stage END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    crawl_status,
                    crawl_error,
                    site_title,
                    site_description,
                    site_summary,
                    pages_crawled,
                    json.dumps(emails or [], ensure_ascii=False),
                    selected_email,
                    now,
                    lead_id,
                ),
            )

    def update_lead_ai(
        self,
        lead_id: int,
        *,
        ai_status: str,
        ai_error: str = "",
        business_type: str = "",
        match_score: int | None = None,
        match_reason: str = "",
        personalization_hooks: list[str] | None = None,
        ai_raw: dict[str, Any] | None = None,
        stage: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE leads
                SET ai_status = ?,
                    ai_error = ?,
                    business_type = ?,
                    match_score = ?,
                    match_reason = ?,
                    personalization_hooks = ?,
                    ai_raw_json = ?,
                    stage = COALESCE(?, stage),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    ai_status,
                    ai_error,
                    business_type,
                    match_score,
                    match_reason,
                    json.dumps(personalization_hooks or [], ensure_ascii=False),
                    json.dumps(ai_raw or {}, ensure_ascii=False),
                    stage,
                    now,
                    lead_id,
                ),
            )

    def update_lead_fields(self, lead_id: int, **fields: Any) -> None:
        allowed = {"selected_email", "stage", "notes", "next_followup_at", "followup_count"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        updates["updated_at"] = utc_now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = [*updates.values(), lead_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE leads SET {set_clause} WHERE id = ?", values)

    # --- Email drafts ---

    def create_draft(
        self,
        *,
        lead_id: int,
        step_number: int,
        to_email: str,
        subject: str,
        body: str,
        message_id: str = "",
        in_reply_to: str = "",
        references_header: str = "",
    ) -> int:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO email_drafts (
                    lead_id, step_number, to_email, subject, body, status,
                    message_id, in_reply_to, references_header, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending_review', ?, ?, ?, ?, ?)
                """,
                (
                    lead_id,
                    step_number,
                    to_email,
                    subject,
                    body,
                    message_id,
                    in_reply_to,
                    references_header,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE leads
                SET stage = CASE
                    WHEN stage IN ('new', 'enriched', 'qualified', 'followup_due') THEN 'draft_ready'
                    ELSE stage
                END,
                updated_at = ?
                WHERE id = ?
                """,
                (now, lead_id),
            )
            return int(cur.lastrowid)

    def get_draft(self, draft_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT d.*, l.name AS lead_name, l.website AS lead_website,
                       l.business_type AS lead_business_type, l.match_score AS lead_match_score,
                       l.match_reason AS lead_match_reason, l.country AS lead_country,
                       l.address AS lead_address, l.stage AS lead_stage
                FROM email_drafts d
                JOIN leads l ON l.id = d.lead_id
                WHERE d.id = ?
                """,
                (draft_id,),
            ).fetchone()
            return self._row_to_dict(row)

    def list_drafts(self, status: str | None = "pending_review", limit: int = 100) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if status:
            clauses.append("d.status = ?")
            params.append(status)
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT d.*, l.name AS lead_name, l.website AS lead_website,
                       l.business_type AS lead_business_type, l.match_score AS lead_match_score,
                       l.match_reason AS lead_match_reason, l.country AS lead_country,
                       l.stage AS lead_stage
                FROM email_drafts d
                JOIN leads l ON l.id = d.lead_id
                WHERE {' AND '.join(clauses)}
                ORDER BY COALESCE(l.match_score, 0) DESC, d.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def update_draft(
        self,
        draft_id: int,
        *,
        to_email: str | None = None,
        subject: str | None = None,
        body: str | None = None,
        status: str | None = None,
        message_id: str | None = None,
    ) -> None:
        updates: dict[str, Any] = {}
        if to_email is not None:
            updates["to_email"] = to_email.strip()
        if subject is not None:
            updates["subject"] = subject.strip()
        if body is not None:
            updates["body"] = body
        if status is not None:
            updates["status"] = status
        if message_id is not None:
            updates["message_id"] = message_id
        if not updates:
            return
        updates["updated_at"] = utc_now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE email_drafts SET {set_clause} WHERE id = ?",
                [*updates.values(), draft_id],
            )
            if to_email is not None:
                conn.execute(
                    """
                    UPDATE leads SET selected_email = ?, updated_at = ?
                    WHERE id = (SELECT lead_id FROM email_drafts WHERE id = ?)
                    """,
                    (to_email.strip(), updates["updated_at"], draft_id),
                )

    def mark_draft_synced(self, draft_id: int, message_id: str, gmail_uid: str = "") -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE email_drafts
                SET message_id = ?, gmail_draft_uid = ?, gmail_synced_at = ?,
                    error_message = '', updated_at = ?
                WHERE id = ?
                """,
                (message_id, gmail_uid, now, now, draft_id),
            )

    def mark_draft_sent(
        self,
        draft_id: int,
        *,
        message_id: str,
        next_followup_days: int | None,
    ) -> None:
        now = utc_now_iso()
        next_fu = future_utc_iso(next_followup_days) if next_followup_days is not None else ""
        with self.connect() as conn:
            draft = conn.execute(
                "SELECT * FROM email_drafts WHERE id = ?", (draft_id,)
            ).fetchone()
            if not draft:
                return
            conn.execute(
                """
                UPDATE email_drafts
                SET status = 'sent', message_id = ?, sent_at = ?, error_message = '', updated_at = ?
                WHERE id = ?
                """,
                (message_id, now, now, draft_id),
            )
            # step_number == 1 is initial outreach; >= 2 increments followup_count
            fu_inc = 1 if int(draft["step_number"]) > 1 else 0
            conn.execute(
                """
                UPDATE leads
                SET stage = 'contacted',
                    selected_email = ?,
                    followup_count = followup_count + ?,
                    last_contacted_at = ?,
                    next_followup_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (draft["to_email"], fu_inc, now, next_fu, now, draft["lead_id"]),
            )

    def mark_draft_error(self, draft_id: int, error_message: str) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE email_drafts SET error_message = ?, updated_at = ? WHERE id = ?",
                (error_message, now, draft_id),
            )

    def discard_pending_drafts_for_lead(self, lead_id: int) -> int:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE email_drafts
                SET status = 'discarded', updated_at = ?
                WHERE lead_id = ? AND status IN ('pending_review', 'approved')
                """,
                (now, lead_id),
            )
            return int(cur.rowcount)

    # --- Email messages & reply tracking ---

    def log_email_message(
        self,
        *,
        lead_id: int,
        direction: str,
        message_id: str = "",
        in_reply_to: str = "",
        references_header: str = "",
        from_email: str = "",
        to_email: str = "",
        subject: str = "",
        snippet: str = "",
        body_text: str = "",
        received_or_sent_at: str = "",
        raw_uid: str = "",
    ) -> int | None:
        now = utc_now_iso()
        ts = received_or_sent_at or now
        with self.connect() as conn:
            if direction == "inbound" and message_id:
                dup = conn.execute(
                    "SELECT id FROM email_messages WHERE direction = 'inbound' AND message_id = ?",
                    (message_id,),
                ).fetchone()
                if dup:
                    return None
            cur = conn.execute(
                """
                INSERT INTO email_messages (
                    lead_id, direction, message_id, in_reply_to, references_header,
                    from_email, to_email, subject, snippet, body_text,
                    received_or_sent_at, raw_uid, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead_id,
                    direction,
                    message_id,
                    in_reply_to,
                    references_header,
                    from_email,
                    to_email,
                    subject,
                    snippet,
                    body_text,
                    ts,
                    raw_uid,
                    now,
                ),
            )
            if direction == "inbound":
                conn.execute(
                    """
                    UPDATE leads
                    SET stage = 'replied',
                        last_replied_at = ?,
                        next_followup_at = '',
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (ts, now, lead_id),
                )
                conn.execute(
                    """
                    UPDATE email_drafts
                    SET status = 'discarded', updated_at = ?
                    WHERE lead_id = ? AND status IN ('pending_review', 'approved')
                    """,
                    (now, lead_id),
                )
            return int(cur.lastrowid)

    def list_messages_for_lead(self, lead_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM email_messages WHERE lead_id = ? ORDER BY id ASC",
                (lead_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_outbound_tracking_index(self) -> tuple[dict[str, int], dict[str, int]]:
        """Return (message_id -> lead_id, lowercase_email -> lead_id) for reply matching."""
        msg_map: dict[str, int] = {}
        email_map: dict[str, int] = {}
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT lead_id, message_id, to_email
                FROM email_messages
                WHERE direction = 'outbound'
                """
            ).fetchall()
            for r in rows:
                if r["message_id"]:
                    msg_map[r["message_id"].strip().lower()] = int(r["lead_id"])
                if r["to_email"]:
                    email_map[r["to_email"].strip().lower()] = int(r["lead_id"])

            lead_rows = conn.execute(
                "SELECT id, selected_email FROM leads WHERE stage IN ('contacted', 'followup_due') AND selected_email != ''"
            ).fetchall()
            for lr in lead_rows:
                email_map.setdefault(lr["selected_email"].strip().lower(), int(lr["id"]))
        return msg_map, email_map

    def get_leads_due_for_followup(self, max_followups: int, limit: int = 20) -> list[dict[str, Any]]:
        now = utc_now_iso()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT l.*
                FROM leads l
                WHERE l.stage IN ('contacted', 'followup_due')
                  AND l.followup_count < ?
                  AND l.next_followup_at != ''
                  AND l.next_followup_at <= ?
                  AND l.selected_email != ''
                  AND NOT EXISTS (
                      SELECT 1 FROM email_drafts d
                      WHERE d.lead_id = l.id AND d.status IN ('pending_review', 'approved')
                  )
                ORDER BY l.next_followup_at ASC
                LIMIT ?
                """,
                (max_followups, now, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_dashboard_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            total_leads = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
            with_email = conn.execute(
                "SELECT COUNT(*) FROM leads WHERE selected_email != ''"
            ).fetchone()[0]
            qualified = conn.execute(
                "SELECT COUNT(*) FROM leads WHERE match_score >= 60"
            ).fetchone()[0]
            pending_drafts = conn.execute(
                "SELECT COUNT(*) FROM email_drafts WHERE status = 'pending_review'"
            ).fetchone()[0]
            contacted = conn.execute(
                "SELECT COUNT(*) FROM leads WHERE stage IN ('contacted', 'followup_due')"
            ).fetchone()[0]
            replied = conn.execute(
                "SELECT COUNT(*) FROM leads WHERE stage = 'replied'"
            ).fetchone()[0]
            stage_rows = conn.execute(
                "SELECT stage, COUNT(*) AS cnt FROM leads GROUP BY stage"
            ).fetchall()
            return {
                "total_leads": total_leads,
                "with_email": with_email,
                "qualified": qualified,
                "pending_drafts": pending_drafts,
                "contacted": contacted,
                "replied": replied,
                "stages": {r["stage"]: r["cnt"] for r in stage_rows},
            }
