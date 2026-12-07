"""AI lead qualification, business-type classification, and outreach drafting."""

from __future__ import annotations

import json
from typing import Any

from .llm_client import LLMClient

QUALIFY_SYSTEM_PROMPT = """You are a senior B2B international trade sales analyst and copywriter.
Your job is to evaluate whether a prospect found on Google Maps matches the seller's Ideal Customer Profile (ICP), classify the prospect's business type, score the match from 0 to 100, and draft a concise, personalized B2B cold outreach email.

Rules:
1. Be honest and strict in scoring: if the prospect appears to be an excluded type (e.g., B2C end consumer, unrelated service, or poor fit), give a low score (< 45).
2. Personalize the email using concrete details observed on the prospect's website or Maps category (product lines, region, application focus). Never invent fake facts about the prospect.
3. Keep the outreach email crisp, human, consultative, and spam-free (no ALL CAPS, no excessive exclamation marks, no generic "Dear Sir/Madam" if avoidable — "Hi [Company] Team," works well when no contact person name is known).
4. Write `match_reason` in Simplified Chinese so the user can review leads quickly, while writing `email_subject` and `email_body` in the seller's requested `email_language`.
5. Return ONLY a valid JSON object with exact keys:
   - "business_type": string (e.g. "Distributor", "Wholesaler", "Importer", "OEM/Manufacturer", "Contractor", "Retailer", "Service Provider", "Other")
   - "match_score": integer (0-100)
   - "match_reason": string (in Chinese, 1-3 sentences explaining fit/risk)
   - "personalization_hooks": array of 1-3 short strings
   - "email_subject": string
   - "email_body": string (including greeting, body, CTA, and signature)
"""

FOLLOWUP_SYSTEM_PROMPT = """You are a senior B2B export sales representative writing a polite, concise follow-up email.
Rules:
1. Keep it very short (60-110 words), friendly, and low-pressure.
2. Reference the previous email briefly without sounding robotic or pushy.
3. Add one small helpful angle (e.g., offering a quick spec sheet, sample policy, or relevant product match for their business).
4. Write in the seller's requested `email_language`.
5. Return ONLY a valid JSON object with keys:
   - "email_subject": string (usually "Re: <previous subject>")
   - "email_body": string (including greeting, short follow-up, and signature)
"""


def _build_signature(profile: dict[str, Any], sender_name: str, sender_company: str) -> str:
    sig = str(profile.get("signature") or "").strip()
    if sig:
        return sig
    parts = ["Best regards,"]
    if sender_name:
        parts.append(sender_name)
    if sender_company:
        parts.append(sender_company)
    return "\n".join(parts)


def analyze_lead_and_draft(
    *,
    lead: dict[str, Any],
    profile: dict[str, Any],
    llm: LLMClient,
    sender_name: str = "",
    sender_company: str = "",
) -> dict[str, Any]:
    """Evaluate a lead's fit and generate a personalized initial outreach draft."""
    signature = _build_signature(profile, sender_name, sender_company)
    context = {
        "seller_profile": {
            "company_name": profile.get("company_name") or sender_company,
            "sender_name": sender_name,
            "sender_title": profile.get("sender_title", ""),
            "products": profile.get("products", []),
            "value_propositions": profile.get("value_propositions", []),
            "ideal_customer_types": profile.get("ideal_customer_types", []),
            "excluded_customer_types": profile.get("excluded_customer_types", []),
            "email_language": profile.get("email_language", "English"),
            "email_tone": profile.get("email_tone", "concise, professional, non-pushy"),
            "call_to_action": profile.get("call_to_action", ""),
            "signature": signature,
        },
        "prospect": {
            "name": lead.get("name", ""),
            "maps_category": lead.get("category", ""),
            "address": lead.get("address", ""),
            "country": lead.get("country", ""),
            "website": lead.get("website", ""),
            "rating": lead.get("rating"),
            "reviews_count": lead.get("reviews_count"),
            "crawl_status": lead.get("crawl_status", ""),
            "site_title": lead.get("site_title", ""),
            "site_description": lead.get("site_description", ""),
            "site_summary": (lead.get("site_summary") or "")[:3000],
            "selected_email": lead.get("selected_email", ""),
        },
    }

    user_prompt = (
        "Analyze the prospect below against the seller profile and generate the JSON evaluation and cold email:\n\n"
        + json.dumps(context, ensure_ascii=False, indent=2)
    )
    res = llm.chat_json(QUALIFY_SYSTEM_PROMPT, user_prompt, temperature=0.3)

    try:
        score = int(res.get("match_score", 0))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(100, score))

    hooks = res.get("personalization_hooks") or []
    if not isinstance(hooks, list):
        hooks = [str(hooks)]

    return {
        "business_type": str(res.get("business_type") or "Other").strip(),
        "match_score": score,
        "match_reason": str(res.get("match_reason") or "").strip(),
        "personalization_hooks": [str(h).strip() for h in hooks if str(h).strip()],
        "email_subject": str(res.get("email_subject") or f"Partnership Inquiry - {profile.get('company_name', '')}").strip(),
        "email_body": str(res.get("email_body") or "").strip(),
        "raw": res,
    }


def generate_followup_email(
    *,
    lead: dict[str, Any],
    last_outbound_subject: str,
    last_outbound_body: str,
    step_number: int,
    profile: dict[str, Any],
    llm: LLMClient,
    sender_name: str = "",
    sender_company: str = "",
) -> dict[str, str]:
    """Generate a personalized follow-up email referencing prior outreach."""
    signature = _build_signature(profile, sender_name, sender_company)
    payload = {
        "followup_round": step_number - 1,
        "seller_company": profile.get("company_name") or sender_company,
        "products": profile.get("products", []),
        "value_propositions": profile.get("value_propositions", []),
        "email_language": profile.get("email_language", "English"),
        "signature": signature,
        "prospect": {
            "name": lead.get("name", ""),
            "business_type": lead.get("business_type", ""),
            "site_title": lead.get("site_title", ""),
            "personalization_hooks": lead.get("personalization_hooks", "[]"),
        },
        "previous_email": {
            "subject": last_outbound_subject,
            "body": last_outbound_body[:1500],
        },
    }
    user_prompt = (
        "Write a concise B2B follow-up email based on the context below:\n\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    res = llm.chat_json(FOLLOWUP_SYSTEM_PROMPT, user_prompt, temperature=0.35)
    default_subject = (
        last_outbound_subject
        if last_outbound_subject.lower().startswith("re:")
        else f"Re: {last_outbound_subject}"
    )
    return {
        "email_subject": str(res.get("email_subject") or default_subject).strip(),
        "email_body": str(res.get("email_body") or "").strip(),
    }
