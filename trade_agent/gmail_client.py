"""Gmail integration via standard-library IMAP and SMTP (App Password)."""

from __future__ import annotations

import email
import imaplib
import re
import smtplib
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.message import EmailMessage, Message
from email.parser import BytesHeaderParser
from email.utils import formataddr, make_msgid, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any


class GmailClientError(RuntimeError):
    """Raised on Gmail configuration, IMAP, or SMTP errors."""


def decode_mime_header(value: str | None) -> str:
    """Decode RFC 2047 MIME-encoded email headers safely."""
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


class _StripHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style") and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            s = " ".join(data.split())
            if s:
                self.parts.append(s)


def extract_email_body(msg: Message) -> str:
    """Extract readable plain text from a MIME email message."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except LookupError:
                text = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(text)
            elif ctype == "text/html":
                html_parts.append(text)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except LookupError:
                text = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(text)
            else:
                plain_parts.append(text)

    if plain_parts:
        return "\n".join(plain_parts).strip()
    if html_parts:
        parser = _StripHTMLParser()
        parser.feed("\n".join(html_parts))
        return " ".join(parser.parts).strip()
    return ""


def detect_drafts_mailbox(imap: imaplib.IMAP4_SSL) -> str:
    """Detect the Gmail Drafts mailbox name via IMAP LIST special-use attributes."""
    status, lines = imap.list()
    if status == "OK" and lines:
        for raw_line in lines:
            if not raw_line:
                continue
            line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
            if "\\Drafts" in line:
                match = re.search(r'"([^"]+)"\s*$', line)
                if match:
                    return match.group(1)
                parts = line.rsplit(" ", 1)
                if len(parts) == 2:
                    return parts[1].strip('"')
    return "[Gmail]/Drafts"


def _quote_mailbox(name: str) -> str:
    if name.startswith('"') and name.endswith('"'):
        return name
    return f'"{name}"'


@dataclass(slots=True)
class InboundReply:
    """Matched reply email from a prospect."""

    lead_id: int
    message_id: str
    in_reply_to: str
    references_header: str
    from_email: str
    to_email: str
    subject: str
    snippet: str
    body_text: str
    received_at: str
    raw_uid: str


class GmailClient:
    """Gmail IMAP + SMTP client using Google App Password."""

    IMAP_HOST = "imap.gmail.com"
    IMAP_PORT = 993
    SMTP_HOST = "smtp.gmail.com"
    SMTP_PORT = 465

    def __init__(
        self,
        *,
        gmail_address: str,
        app_password: str,
        sender_name: str = "",
    ) -> None:
        self.gmail_address = gmail_address.strip()
        self.app_password = app_password.strip().replace(" ", "")
        self.sender_name = sender_name.strip()

    def _ensure_configured(self) -> None:
        if not self.gmail_address or not self.app_password:
            raise GmailClientError(
                "GMAIL_ADDRESS and GMAIL_APP_PASSWORD must be configured in .env."
            )

    def build_message(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        message_id: str = "",
        in_reply_to: str = "",
        references_header: str = "",
    ) -> EmailMessage:
        """Build an RFC-2822 EmailMessage with proper threading headers."""
        self._ensure_configured()
        domain = self.gmail_address.split("@", 1)[1] if "@" in self.gmail_address else "gmail.com"
        msg_id = message_id.strip() or make_msgid(domain=domain)

        msg = EmailMessage()
        msg["From"] = (
            formataddr((self.sender_name, self.gmail_address))
            if self.sender_name
            else self.gmail_address
        )
        msg["To"] = to_email.strip()
        msg["Subject"] = subject.strip()
        msg["Message-ID"] = msg_id
        if in_reply_to.strip():
            msg["In-Reply-To"] = in_reply_to.strip()
        if references_header.strip():
            msg["References"] = references_header.strip()
        elif in_reply_to.strip():
            msg["References"] = in_reply_to.strip()

        msg.set_content(body, subtype="plain", charset="utf-8")
        return msg

    def save_draft(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        message_id: str = "",
        in_reply_to: str = "",
        references_header: str = "",
    ) -> tuple[str, str]:
        """Create or replace a draft in Gmail [Gmail]/Drafts via IMAP APPEND.

        Returns (message_id, gmail_uid_or_empty).
        """
        msg = self.build_message(
            to_email=to_email,
            subject=subject,
            body=body,
            message_id=message_id,
            in_reply_to=in_reply_to,
            references_header=references_header,
        )
        final_msg_id = str(msg["Message-ID"])

        try:
            with imaplib.IMAP4_SSL(self.IMAP_HOST, self.IMAP_PORT, timeout=30) as imap:
                imap.login(self.gmail_address, self.app_password)
                drafts_box = detect_drafts_mailbox(imap)
                quoted_box = _quote_mailbox(drafts_box)

                # Remove older draft with the same Message-ID to prevent duplicates.
                if message_id:
                    self._delete_by_message_id(imap, quoted_box, message_id)

                status, resp = imap.append(
                    quoted_box,
                    "\\Draft",
                    imaplib.Time2Internaldate(time.time()),
                    msg.as_bytes(),
                )
                if status != "OK":
                    raise GmailClientError(f"IMAP APPEND failed: {resp}")

                uid = ""
                if resp and resp[0]:
                    decoded = resp[0].decode("utf-8", errors="replace") if isinstance(resp[0], bytes) else str(resp[0])
                    m = re.search(r"APPENDUID\s+\d+\s+(\d+)", decoded)
                    if m:
                        uid = m.group(1)
                return final_msg_id, uid
        except imaplib.IMAP4.error as exc:
            raise GmailClientError(f"Gmail IMAP draft error: {exc}") from exc
        except OSError as exc:
            raise GmailClientError(f"Gmail IMAP connection error: {exc}") from exc

    @staticmethod
    def _delete_by_message_id(imap: imaplib.IMAP4_SSL, quoted_box: str, message_id: str) -> None:
        try:
            st, _ = imap.select(quoted_box)
            if st != "OK":
                return
            clean_id = message_id.replace('"', "")
            st2, data = imap.uid("SEARCH", None, f'HEADER Message-ID "{clean_id}"')
            if st2 == "OK" and data and data[0]:
                for uid in data[0].split():
                    imap.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
                imap.expunge()
        except Exception:
            pass

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body: str,
        message_id: str = "",
        in_reply_to: str = "",
        references_header: str = "",
        cleanup_gmail_draft: bool = True,
    ) -> str:
        """Send an email via Gmail SMTP_SSL after human confirmation. Returns Message-ID."""
        msg = self.build_message(
            to_email=to_email,
            subject=subject,
            body=body,
            message_id=message_id,
            in_reply_to=in_reply_to,
            references_header=references_header,
        )
        final_msg_id = str(msg["Message-ID"])

        try:
            with smtplib.SMTP_SSL(self.SMTP_HOST, self.SMTP_PORT, timeout=30) as smtp:
                smtp.login(self.gmail_address, self.app_password)
                smtp.send_message(msg)
        except smtplib.SMTPException as exc:
            raise GmailClientError(f"Gmail SMTP send error: {exc}") from exc
        except OSError as exc:
            raise GmailClientError(f"Gmail SMTP connection error: {exc}") from exc

        if cleanup_gmail_draft and message_id:
            try:
                with imaplib.IMAP4_SSL(self.IMAP_HOST, self.IMAP_PORT, timeout=20) as imap:
                    imap.login(self.gmail_address, self.app_password)
                    drafts_box = _quote_mailbox(detect_drafts_mailbox(imap))
                    self._delete_by_message_id(imap, drafts_box, message_id)
            except Exception:
                # Best-effort cleanup; the email has already been sent.
                pass

        return final_msg_id

    def fetch_recent_replies(
        self,
        *,
        outbound_msg_map: dict[str, int],
        contacted_email_map: dict[str, int],
        days: int = 14,
    ) -> list[InboundReply]:
        """Scan Gmail INBOX via IMAP for replies matching sent Message-IDs or lead emails."""
        self._ensure_configured()
        if not outbound_msg_map and not contacted_email_map:
            return []

        since_date = (datetime.now(timezone.utc) - timedelta(days=max(1, days))).strftime("%d-%b-%Y")
        replies: list[InboundReply] = []
        header_parser = BytesHeaderParser()

        try:
            with imaplib.IMAP4_SSL(self.IMAP_HOST, self.IMAP_PORT, timeout=30) as imap:
                imap.login(self.gmail_address, self.app_password)
                st, _ = imap.select("INBOX", readonly=True)
                if st != "OK":
                    raise GmailClientError("Failed to select INBOX.")

                st, data = imap.uid("SEARCH", None, f'(SINCE "{since_date}")')
                if st != "OK" or not data or not data[0]:
                    return []

                uids = data[0].split()
                own_addr = self.gmail_address.lower()
                matched_uids: list[tuple[bytes, int]] = []

                # Step 1: Fetch only headers first to minimize bandwidth.
                for uid in uids:
                    fst, msg_data = imap.uid(
                        "FETCH",
                        uid,
                        "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES FROM TO SUBJECT DATE)])",
                    )
                    if fst != "OK" or not msg_data:
                        continue
                    raw_hdr = b""
                    for item in msg_data:
                        if isinstance(item, tuple) and len(item) >= 2:
                            raw_hdr = item[1]
                            break
                    if not raw_hdr:
                        continue

                    hdr = header_parser.parsebytes(raw_hdr)
                    from_email = parseaddr(hdr.get("From") or "")[1].strip().lower()
                    if not from_email or from_email == own_addr:
                        continue

                    in_reply_to = (hdr.get("In-Reply-To") or "").strip().lower()
                    refs = (hdr.get("References") or "").lower()
                    ref_tokens = {tok.strip() for tok in refs.split() if tok.strip()}

                    lead_id: int | None = None
                    if in_reply_to and in_reply_to in outbound_msg_map:
                        lead_id = outbound_msg_map[in_reply_to]
                    else:
                        for tok in ref_tokens:
                            if tok in outbound_msg_map:
                                lead_id = outbound_msg_map[tok]
                                break
                    if lead_id is None and from_email in contacted_email_map:
                        lead_id = contacted_email_map[from_email]

                    if lead_id is not None:
                        matched_uids.append((uid, lead_id))

                # Step 2: Fetch full message only for matched prospect replies.
                for uid, lead_id in matched_uids:
                    fst, full_data = imap.uid("FETCH", uid, "(BODY.PEEK[])")
                    if fst != "OK" or not full_data:
                        continue
                    raw_bytes = b""
                    for item in full_data:
                        if isinstance(item, tuple) and len(item) >= 2:
                            raw_bytes = item[1]
                            break
                    if not raw_bytes:
                        continue

                    parsed = email.message_from_bytes(raw_bytes)
                    msg_id = (parsed.get("Message-ID") or "").strip()
                    in_reply_to = (parsed.get("In-Reply-To") or "").strip()
                    refs_hdr = (parsed.get("References") or "").strip()
                    from_email = parseaddr(parsed.get("From") or "")[1].strip().lower()
                    to_email = parseaddr(parsed.get("To") or "")[1].strip().lower()
                    subject = decode_mime_header(parsed.get("Subject"))
                    body_text = extract_email_body(parsed)
                    snippet = " ".join(body_text.split())[:240]

                    raw_date = parsed.get("Date") or ""
                    try:
                        dt = parsedate_to_datetime(raw_date)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        received_at = dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
                    except Exception:
                        received_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

                    replies.append(
                        InboundReply(
                            lead_id=lead_id,
                            message_id=msg_id,
                            in_reply_to=in_reply_to,
                            references_header=refs_hdr,
                            from_email=from_email,
                            to_email=to_email,
                            subject=subject,
                            snippet=snippet,
                            body_text=body_text[:6000],
                            received_at=received_at,
                            raw_uid=uid.decode("ascii", errors="ignore"),
                        )
                    )
        except imaplib.IMAP4.error as exc:
            raise GmailClientError(f"Gmail IMAP reply sync error: {exc}") from exc
        except OSError as exc:
            raise GmailClientError(f"Gmail IMAP connection error: {exc}") from exc

        return replies
