"""End-to-end orchestration pipeline for lead discovery, enrichment, outreach, and tracking."""

from __future__ import annotations

import json
from typing import Any, Callable

from .analyzer import analyze_lead_and_draft, generate_followup_email
from .config import AppConfig
from .db import Database
from .gmail_client import GmailClient
from .llm_client import LLMClient
from .serper_maps import SerperMapsClient, normalize_serper_place
from .web_analyzer import analyze_website


class TradePipeline:
    """Coordinates Google Maps discovery, web analysis, AI scoring, and Gmail workflow."""

    def __init__(
        self,
        config: AppConfig,
        db: Database | None = None,
        maps_client: SerperMapsClient | None = None,
        llm_client: LLMClient | None = None,
        gmail_client: GmailClient | None = None,
    ) -> None:
        self.config = config
        self.db = db or Database(config.db_path)
        self.maps = maps_client or SerperMapsClient(
            api_key=config.serper_api_key,
            endpoint=config.serper_maps_url,
            timeout=config.http_timeout,
        )
        self.llm = llm_client or LLMClient(
            provider=config.llm_provider,
            api_key=config.llm_api_key,
            model=config.llm_model,
            base_url=config.llm_base_url,
            timeout=config.http_timeout,
        )
        self.gmail = gmail_client or GmailClient(
            gmail_address=config.gmail_address,
            app_password=config.gmail_app_password,
            sender_name=config.sender_name,
        )

    def discover(
        self,
        query: str,
        *,
        location: str = "",
        gl: str = "",
        hl: str = "en",
        pages: int = 1,
    ) -> dict[str, Any]:
        """Search Google Maps via Serper and store deduplicated leads."""
        run_id = self.db.create_search_run(query, location, gl, hl, pages)
        places = self.maps.search_maps(
            query,
            location=location,
            gl=gl,
            hl=hl,
            pages=pages,
            search_run_id=run_id,
        )
        created_count = 0
        for item in places:
            _, created = self.db.upsert_lead(item)
            if created:
                created_count += 1
        self.db.finish_search_run(run_id, len(places), created_count)
        return {
            "run_id": run_id,
            "total_found": len(places),
            "new_leads": created_count,
            "existing_updated": len(places) - created_count,
        }

    def import_places_json(
        self,
        places: list[dict[str, Any]],
        *,
        query: str = "manual-import",
        country: str = "",
    ) -> dict[str, int]:
        """Import raw Serper-like places JSON directly into SQLite (useful for offline testing)."""
        created = 0
        for raw in places:
            norm = normalize_serper_place(raw, search_query=query, country=country)
            _, is_new = self.db.upsert_lead(norm)
            if is_new:
                created += 1
        return {"total": len(places), "new_leads": created}

    def enrich(
        self,
        *,
        limit: int = 20,
        force: bool = False,
        sync_gmail_drafts: bool = False,
        progress_cb: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Crawl websites, extract emails, run AI scoring, and create outreach drafts."""
        leads = self.db.get_leads_for_enrichment(limit=limit, force=force)
        stats = {
            "processed": 0,
            "crawled_ok": 0,
            "emails_found": 0,
            "qualified": 0,
            "drafts_created": 0,
            "errors": 0,
        }

        for lead in leads:
            lead_id = int(lead["id"])
            stats["processed"] += 1
            if progress_cb:
                progress_cb(f"[{stats['processed']}/{len(leads)}] Processing: {lead['name']}")

            # Step 1: Website crawl & email extraction
            if force or lead["crawl_status"] == "pending":
                crawl = analyze_website(
                    lead.get("website") or "",
                    timeout=self.config.crawl_timeout,
                )
                self.db.update_lead_crawl(
                    lead_id,
                    crawl_status=crawl.status,
                    crawl_error=crawl.error,
                    site_title=crawl.site_title,
                    site_description=crawl.site_description,
                    site_summary=crawl.site_summary,
                    pages_crawled=crawl.pages_crawled,
                    emails=crawl.emails,
                    selected_email=crawl.best_email,
                )
                if crawl.status == "crawled":
                    stats["crawled_ok"] += 1
                if crawl.best_email:
                    stats["emails_found"] += 1
                lead = self.db.get_lead(lead_id) or lead

            # Step 2: AI analysis & email draft generation
            if force or lead["ai_status"] == "pending":
                try:
                    ai = analyze_lead_and_draft(
                        lead=lead,
                        profile=self.config.profile,
                        llm=self.llm,
                        sender_name=self.config.sender_name,
                        sender_company=self.config.sender_company,
                    )
                    is_qualified = ai["match_score"] >= self.config.min_score_for_draft
                    new_stage = "qualified" if is_qualified else "disqualified"
                    self.db.update_lead_ai(
                        lead_id,
                        ai_status="analyzed",
                        business_type=ai["business_type"],
                        match_score=ai["match_score"],
                        match_reason=ai["match_reason"],
                        personalization_hooks=ai["personalization_hooks"],
                        ai_raw=ai["raw"],
                        stage=new_stage if lead["stage"] in ("new", "enriched", "qualified", "disqualified") else None,
                    )
                    if is_qualified:
                        stats["qualified"] += 1
                        # Create a draft for human review (only if no active pending draft exists)
                        existing_drafts = [
                            d
                            for d in self.db.list_drafts(status="pending_review", limit=200)
                            if int(d["lead_id"]) == lead_id
                        ]
                        if not existing_drafts and ai["email_body"]:
                            draft_id = self.db.create_draft(
                                lead_id=lead_id,
                                step_number=1,
                                to_email=lead.get("selected_email") or "",
                                subject=ai["email_subject"],
                                body=ai["email_body"],
                            )
                            stats["drafts_created"] += 1
                            if sync_gmail_drafts and (lead.get("selected_email") or ""):
                                try:
                                    self.sync_draft_to_gmail(draft_id)
                                except Exception as sync_exc:
                                    self.db.mark_draft_error(draft_id, str(sync_exc))
                except Exception as exc:
                    stats["errors"] += 1
                    self.db.update_lead_ai(
                        lead_id,
                        ai_status="failed",
                        ai_error=str(exc)[:300],
                    )
        return stats

    def sync_draft_to_gmail(self, draft_id: int) -> dict[str, Any]:
        """Push a local draft into Gmail's [Gmail]/Drafts folder via IMAP."""
        draft = self.db.get_draft(draft_id)
        if not draft:
            raise ValueError(f"Draft #{draft_id} not found.")
        if not draft["to_email"]:
            raise ValueError(f"Draft #{draft_id} has no recipient email address yet.")

        msg_id, uid = self.gmail.save_draft(
            to_email=draft["to_email"],
            subject=draft["subject"],
            body=draft["body"],
            message_id=draft.get("message_id") or "",
            in_reply_to=draft.get("in_reply_to") or "",
            references_header=draft.get("references_header") or "",
        )
        self.db.mark_draft_synced(draft_id, msg_id, uid)
        return {"draft_id": draft_id, "message_id": msg_id, "gmail_uid": uid}

    def send_confirmed_draft(self, draft_id: int) -> dict[str, Any]:
        """Send an explicitly human-confirmed draft via Gmail SMTP and schedule follow-up."""
        draft = self.db.get_draft(draft_id)
        if not draft:
            raise ValueError(f"Draft #{draft_id} not found.")
        if draft["status"] == "sent":
            raise ValueError(f"Draft #{draft_id} has already been sent.")
        if not draft["to_email"].strip():
            raise ValueError(f"Draft #{draft_id} cannot be sent without a recipient email.")

        msg_id = self.gmail.send_email(
            to_email=draft["to_email"],
            subject=draft["subject"],
            body=draft["body"],
            message_id=draft.get("message_id") or "",
            in_reply_to=draft.get("in_reply_to") or "",
            references_header=draft.get("references_header") or "",
            cleanup_gmail_draft=True,
        )

        # Compute next follow-up window if under MAX_FOLLOWUPS.
        step = int(draft["step_number"])
        next_days: int | None = None
        if step == 1 and self.config.max_followups >= 1:
            next_days = self.config.followup_days_1
        elif step <= self.config.max_followups:
            next_days = self.config.followup_days_2

        self.db.mark_draft_sent(draft_id, message_id=msg_id, next_followup_days=next_days)
        self.db.log_email_message(
            lead_id=int(draft["lead_id"]),
            direction="outbound",
            message_id=msg_id,
            in_reply_to=draft.get("in_reply_to") or "",
            references_header=draft.get("references_header") or "",
            from_email=self.config.gmail_address,
            to_email=draft["to_email"],
            subject=draft["subject"],
            snippet=" ".join(draft["body"].split())[:240],
            body_text=draft["body"],
        )
        return {"draft_id": draft_id, "message_id": msg_id, "to_email": draft["to_email"]}

    def sync_replies(self, *, days: int = 14) -> dict[str, Any]:
        """Check Gmail INBOX for prospect replies and update CRM stages."""
        msg_map, email_map = self.db.get_outbound_tracking_index()
        replies = self.gmail.fetch_recent_replies(
            outbound_msg_map=msg_map,
            contacted_email_map=email_map,
            days=days,
        )
        logged = 0
        replied_leads: set[int] = set()
        for r in replies:
            inserted_id = self.db.log_email_message(
                lead_id=r.lead_id,
                direction="inbound",
                message_id=r.message_id,
                in_reply_to=r.in_reply_to,
                references_header=r.references_header,
                from_email=r.from_email,
                to_email=r.to_email,
                subject=r.subject,
                snippet=r.snippet,
                body_text=r.body_text,
                received_or_sent_at=r.received_at,
                raw_uid=r.raw_uid,
            )
            if inserted_id is not None:
                logged += 1
                replied_leads.add(r.lead_id)

        return {
            "scanned_matches": len(replies),
            "new_replies_logged": logged,
            "replied_lead_ids": sorted(replied_leads),
        }

    def prepare_followups(
        self,
        *,
        limit: int = 20,
        sync_gmail_drafts: bool = False,
    ) -> dict[str, Any]:
        """Generate follow-up drafts for contacted leads whose follow-up window is due."""
        due_leads = self.db.get_leads_due_for_followup(
            max_followups=self.config.max_followups,
            limit=limit,
        )
        created = 0
        errors = 0

        for lead in due_leads:
            lead_id = int(lead["id"])
            messages = self.db.list_messages_for_lead(lead_id)
            outbound = [m for m in messages if m["direction"] == "outbound"]
            if not outbound:
                continue
            last_out = outbound[-1]
            all_msg_ids = " ".join(m["message_id"] for m in outbound if m.get("message_id")).strip()
            step_number = int(lead["followup_count"]) + 2  # initial was 1, first follow-up is 2

            try:
                fu = generate_followup_email(
                    lead=lead,
                    last_outbound_subject=last_out["subject"],
                    last_outbound_body=last_out["body_text"],
                    step_number=step_number,
                    profile=self.config.profile,
                    llm=self.llm,
                    sender_name=self.config.sender_name,
                    sender_company=self.config.sender_company,
                )
                draft_id = self.db.create_draft(
                    lead_id=lead_id,
                    step_number=step_number,
                    to_email=lead["selected_email"],
                    subject=fu["email_subject"],
                    body=fu["email_body"],
                    in_reply_to=last_out.get("message_id") or "",
                    references_header=all_msg_ids,
                )
                self.db.update_lead_fields(lead_id, stage="followup_due")
                created += 1
                if sync_gmail_drafts:
                    try:
                        self.sync_draft_to_gmail(draft_id)
                    except Exception as sync_exc:
                        self.db.mark_draft_error(draft_id, str(sync_exc))
            except Exception:
                errors += 1

        return {"due_leads": len(due_leads), "drafts_created": created, "errors": errors}
