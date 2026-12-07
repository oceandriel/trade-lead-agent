"""Tests for LLM client, Gmail IMAP/SMTP helpers, full pipeline, and Web UI API."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock, patch

from trade_agent.config import AppConfig
from trade_agent.db import Database
from trade_agent.gmail_client import GmailClient, InboundReply, detect_drafts_mailbox
from trade_agent.llm_client import LLMClient, extract_json_object
from trade_agent.pipeline import TradePipeline
from trade_agent.web_ui import make_handler


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._rbuf = io.BytesIO(raw_request)
        self._wbuf = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rbuf if "r" in mode else self._wbuf

    def sendall(self, data: bytes) -> None:
        self._wbuf.write(data)

    def close(self) -> None:
        pass


def _invoke_handler(handler_cls, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n\r\n"
    ).encode("ascii") + payload
    sock = _FakeSocket(headers)
    handler_cls(sock, ("127.0.0.1", 12345), MagicMock())
    raw_resp = sock._wbuf.getvalue().decode("utf-8", errors="replace")
    head, _, resp_body = raw_resp.partition("\r\n\r\n")
    status_code = int(head.splitlines()[0].split()[1])
    return status_code, json.loads(resp_body)


class FakeLLM(LLMClient):
    def __init__(self) -> None:
        super().__init__(provider="openai", api_key="test", model="test-model")

    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.3) -> dict:
        if "follow-up email" in user_prompt.lower():
            return {
                "email_subject": "Re: Commercial LED Partnership",
                "email_body": "Hi Team,\nJust checking in on our LED catalog.\nBest regards,\nAlex",
            }
        return {
            "business_type": "Distributor",
            "match_score": 85,
            "match_reason": "目标客户为欧洲商业照明批发商，与我司产品高度契合。",
            "personalization_hooks": ["Commercial LED systems", "German distribution"],
            "email_subject": "Commercial LED Partnership",
            "email_body": "Hi EuroVolt Team,\nWe noticed your commercial LED line...\nBest regards,\nAlex",
        }


class FakeGmail(GmailClient):
    def __init__(self) -> None:
        super().__init__(gmail_address="me@gmail.com", app_password="secret", sender_name="Alex")
        self.saved_drafts: list[dict] = []
        self.sent_emails: list[dict] = []
        self.mock_replies: list[InboundReply] = []

    def save_draft(self, **kwargs) -> tuple[str, str]:
        self.saved_drafts.append(kwargs)
        return "<draft-1@gmail.com>", "101"

    def send_email(self, **kwargs) -> str:
        self.sent_emails.append(kwargs)
        return kwargs.get("message_id") or "<sent-1@gmail.com>"

    def fetch_recent_replies(self, **kwargs) -> list[InboundReply]:
        return list(self.mock_replies)


class TestLLMAndGmailAndPipeline(unittest.TestCase):
    def test_extract_json_object_with_fences(self) -> None:
        raw = 'Here is the result:\n```json\n{"match_score": 78, "business_type": "Importer"}\n```'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["match_score"], 78)
        self.assertEqual(parsed["business_type"], "Importer")

    def test_llm_openai_and_gemini_requests(self) -> None:
        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.read.return_value = json.dumps(
            {"choices": [{"message": {"content": '{"ok": true}'}}]}
        ).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=fake_resp) as mock_open:
            client = LLMClient(
                provider="openai",
                api_key="k1",
                model="deepseek-chat",
                base_url="https://api.deepseek.com/v1",
            )
            res = client.chat_json("sys", "usr")
            self.assertTrue(res["ok"])
            req = mock_open.call_args[0][0]
            self.assertTrue(req.full_url.endswith("/chat/completions"))

        fake_gem = MagicMock()
        fake_gem.__enter__.return_value = fake_gem
        fake_gem.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": '{"score": 90}'}]}}]}
        ).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=fake_gem) as mock_open:
            gclient = LLMClient(
                provider="gemini",
                api_key="gk",
                model="gemini-2.5-flash",
            )
            res = gclient.chat_json("sys", "usr")
            self.assertEqual(res["score"], 90)
            req = mock_open.call_args[0][0]
            self.assertIn("models/gemini-2.5-flash:generateContent", req.full_url)

    def test_gmail_build_message_and_draft_mailbox_detection(self) -> None:
        gc = GmailClient(gmail_address="sender@gmail.com", app_password="apppw", sender_name="Alex")
        msg = gc.build_message(
            to_email="buyer@example.de",
            subject="Hello",
            body="Body text",
            in_reply_to="<orig@gmail.com>",
        )
        self.assertIsInstance(msg, EmailMessage)
        self.assertEqual(msg["In-Reply-To"], "<orig@gmail.com>")
        self.assertEqual(msg["References"], "<orig@gmail.com>")

        fake_imap = MagicMock()
        fake_imap.list.return_value = (
            "OK",
            [
                b'(\\HasNoChildren) "/" "INBOX"',
                b'(\\HasNoChildren \\Drafts) "/" "[Google Mail]/Entw&APw-rfe"',
            ],
        )
        self.assertEqual(detect_drafts_mailbox(fake_imap), "[Google Mail]/Entw&APw-rfe")

    def test_end_to_end_pipeline_and_web_ui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(
                base_dir=root,
                db_path=root / "leads.db",
                profile_path=root / "profile.json",
                gmail_address="me@gmail.com",
                gmail_app_password="secret",
                sender_name="Alex",
                sender_company="Sunrise Ltd",
                followup_days_1=0,
                profile={"company_name": "Sunrise Ltd", "products": ["LED High Bay"]},
            )
            db = Database(cfg.db_path)
            fake_gmail = FakeGmail()
            pipeline = TradePipeline(
                config=cfg,
                db=db,
                llm_client=FakeLLM(),
                gmail_client=fake_gmail,
            )

            imp = pipeline.import_places_json(
                [
                    {
                        "title": "EuroVolt GmbH",
                        "website": "https://eurovolt.de",
                        "address": "Berlin, Germany",
                        "cid": "111",
                    }
                ],
                country="Germany",
            )
            self.assertEqual(imp["new_leads"], 1)

            with patch("trade_agent.pipeline.analyze_website") as mock_crawl:
                from trade_agent.web_analyzer import WebsiteAnalysisResult

                mock_crawl.return_value = WebsiteAnalysisResult(
                    status="crawled",
                    site_title="EuroVolt",
                    site_summary="Commercial LED wholesale distributor",
                    pages_crawled=2,
                    emails=[{"email": "sales@eurovolt.de", "score": 90}],
                    best_email="sales@eurovolt.de",
                )
                enr = pipeline.enrich(limit=10, sync_gmail_drafts=True)

            self.assertEqual(enr["drafts_created"], 1)
            self.assertEqual(len(fake_gmail.saved_drafts), 1)

            # Test Web UI HTTP handler routes directly in-process (overview -> drafts -> edit -> send).
            handler_cls = make_handler(pipeline)
            st, ov = _invoke_handler(handler_cls, "GET", "/api/overview")
            self.assertEqual(st, 200)
            self.assertEqual(ov["stats"]["pending_drafts"], 1)

            st, dr = _invoke_handler(handler_cls, "GET", "/api/drafts?status=pending_review")
            self.assertEqual(st, 200)
            draft_id = dr["drafts"][0]["id"]

            st, upd = _invoke_handler(
                handler_cls,
                "PATCH",
                f"/api/drafts/{draft_id}",
                {"subject": "Updated LED Partnership"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(upd["draft"]["subject"], "Updated LED Partnership")

            st, sent_res = _invoke_handler(handler_cls, "POST", f"/api/drafts/{draft_id}/send", {})
            self.assertEqual(st, 200)
            self.assertEqual(sent_res["to_email"], "sales@eurovolt.de")
            self.assertEqual(len(fake_gmail.sent_emails), 1)

            # Follow-up generation should create step 2 draft because followup_days_1=0.
            fu_res = pipeline.prepare_followups(limit=10)
            self.assertEqual(fu_res["due_leads"], 1)
            self.assertEqual(fu_res["drafts_created"], 1)

            # Simulate prospect reply sync.
            fake_gmail.mock_replies.append(
                InboundReply(
                    lead_id=1,
                    message_id="<reply-99@eurovolt.de>",
                    in_reply_to="<sent-1@gmail.com>",
                    references_header="<sent-1@gmail.com>",
                    from_email="sales@eurovolt.de",
                    to_email="me@gmail.com",
                    subject="Re: Commercial LED Partnership",
                    snippet="Thanks, please send catalog.",
                    body_text="Thanks, please send catalog.",
                    received_at="2026-12-07T06:00:00+00:00",
                    raw_uid="501",
                )
            )
            rep_res = pipeline.sync_replies(days=7)
            self.assertEqual(rep_res["new_replies_logged"], 1)
            self.assertEqual(db.get_lead(1)["stage"], "replied")


if __name__ == "__main__":
    unittest.main()
