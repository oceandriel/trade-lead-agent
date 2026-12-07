"""Tests for config loading and SQLite persistence."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from trade_agent.config import AppConfig, parse_dotenv
from trade_agent.db import Database, future_utc_iso


class TestConfigAndDatabase(unittest.TestCase):
    def test_parse_dotenv_and_env_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_path = root / ".env"
            env_path.write_text(
                '# comment\nSERPER_API_KEY="abc123"\nexport LLM_MODEL=deepseek-chat # inline\nGMAIL_APP_PASSWORD=abcd efgh ijkl mnop\n',
                encoding="utf-8",
            )
            parsed = parse_dotenv(env_path)
            self.assertEqual(parsed["SERPER_API_KEY"], "abc123")
            self.assertEqual(parsed["LLM_MODEL"], "deepseek-chat")

            old = os.environ.get("LLM_MODEL")
            os.environ["LLM_MODEL"] = "gpt-4o-mini"
            try:
                cfg = AppConfig.load(base_dir=root)
                self.assertEqual(cfg.llm_model, "gpt-4o-mini")
                self.assertEqual(cfg.gmail_app_password, "abcdefghijklmnop")
            finally:
                if old is None:
                    os.environ.pop("LLM_MODEL", None)
                else:
                    os.environ["LLM_MODEL"] = old

    def test_lead_dedup_draft_send_reply_and_followup_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "test.db")
            run_id = db.create_search_run("led distributor", "Germany", "de", "en", 1)

            lead_id, created1 = db.upsert_lead(
                {
                    "dedup_key": "cid:12345",
                    "cid": "12345",
                    "name": "Nordic Light GmbH",
                    "website": "https://nordiclight.de",
                    "search_run_id": run_id,
                }
            )
            self.assertTrue(created1)

            lead_id2, created2 = db.upsert_lead(
                {
                    "dedup_key": "cid:12345",
                    "cid": "12345",
                    "name": "Nordic Light GmbH",
                    "phone": "+49-30-123456",
                    "search_run_id": run_id,
                }
            )
            self.assertFalse(created2)
            self.assertEqual(lead_id, lead_id2)
            self.assertEqual(db.get_lead(lead_id)["phone"], "+49-30-123456")

            db.update_lead_crawl(
                lead_id,
                crawl_status="crawled",
                selected_email="sales@nordiclight.de",
                emails=[{"email": "sales@nordiclight.de", "score": 95}],
            )
            db.update_lead_ai(
                lead_id,
                ai_status="analyzed",
                business_type="Distributor",
                match_score=88,
                match_reason="德国照明分销商，高度匹配。",
                stage="qualified",
            )

            draft_id = db.create_draft(
                lead_id=lead_id,
                step_number=1,
                to_email="sales@nordiclight.de",
                subject="LED High Bay Partnership",
                body="Hello Nordic Light team...",
            )
            self.assertEqual(db.get_lead(lead_id)["stage"], "draft_ready")

            db.mark_draft_sent(draft_id, message_id="<m1@gmail.com>", next_followup_days=-1)
            db.log_email_message(
                lead_id=lead_id,
                direction="outbound",
                message_id="<m1@gmail.com>",
                to_email="sales@nordiclight.de",
                subject="LED High Bay Partnership",
                body_text="Hello Nordic Light team...",
            )

            # Because next_followup_days=-1, lead should immediately appear due for follow-up.
            due = db.get_leads_due_for_followup(max_followups=2)
            self.assertEqual(len(due), 1)
            self.assertEqual(due[0]["id"], lead_id)

            # Creating a follow-up draft removes lead from due queue until processed/sent.
            fu_draft = db.create_draft(
                lead_id=lead_id,
                step_number=2,
                to_email="sales@nordiclight.de",
                subject="Re: LED High Bay Partnership",
                body="Following up...",
                in_reply_to="<m1@gmail.com>",
            )
            self.assertEqual(len(db.get_leads_due_for_followup(max_followups=2)), 0)

            # Logging an inbound reply marks lead as replied and auto-discards pending follow-up draft.
            db.log_email_message(
                lead_id=lead_id,
                direction="inbound",
                message_id="<reply1@nordiclight.de>",
                in_reply_to="<m1@gmail.com>",
                from_email="sales@nordiclight.de",
                subject="Re: LED High Bay Partnership",
                body_text="Please send us your catalog.",
            )
            self.assertEqual(db.get_lead(lead_id)["stage"], "replied")
            self.assertEqual(db.get_draft(fu_draft)["status"], "discarded")
            self.assertTrue(future_utc_iso(3) > "")


if __name__ == "__main__":
    unittest.main()
