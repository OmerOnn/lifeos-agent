from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple


class PrivacyFilter:
    """Small privacy layer before any content is sent to a planner LLM.

    The goal is not perfect security. The goal is a clear product pattern:
    1. drop irrelevant/noisy items early,
    2. redact sensitive tokens,
    3. truncate raw text,
    4. send compact summaries to the final planner instead of full raw content.
    """

    EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
    PHONE_RE = re.compile(r"(?:(?:\+\d{1,3}[\s-]?)?(?:\(?\d{2,4}\)?[\s-]?)?\d{3}[\s-]?\d{4})")
    CREDIT_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
    URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
    OTP_RE = re.compile(r"\b(?:otp|code|verification code|security code)[:\s-]*\d{4,8}\b", re.I)
    LONG_ID_RE = re.compile(r"\b\d{8,12}\b")

    IGNORE_KEYWORDS = [
        "unsubscribe",
        "newsletter",
        "promotion",
        "sale",
        "discount",
        "limited time offer",
        "marketing",
        "no-reply",
        "noreply",
    ]

    ACTION_KEYWORDS = [
        "please",
        "send",
        "submit",
        "review",
        "pay",
        "prepare",
        "confirm",
        "sign",
        "attach",
        "deadline",
        "before",
        "by friday",
        "today",
        "tomorrow",
        "overdue",
    ]

    def should_ignore_email(self, email: Dict[str, Any]) -> Tuple[bool, str]:
        sender = str(email.get("sender", ""))
        subject = str(email.get("subject", ""))
        body = str(email.get("body", ""))
        text = f"{sender} {subject} {body}".lower()

        if any(keyword in text for keyword in self.IGNORE_KEYWORDS):
            # Keep urgent/action messages even if they contain an unsubscribe footer.
            if not any(keyword in text for keyword in self.ACTION_KEYWORDS):
                return True, "Ignored as newsletter/marketing/noise"

        return False, "Kept for summarization"

    def sanitize_text(self, text: str, max_chars: int = 1600) -> str:
        sanitized = text or ""
        sanitized = self.OTP_RE.sub("[REDACTED_CODE]", sanitized)
        sanitized = self.CREDIT_CARD_RE.sub("[REDACTED_CARD]", sanitized)
        sanitized = self.URL_RE.sub("[REDACTED_URL]", sanitized)
        sanitized = self.EMAIL_RE.sub("[REDACTED_EMAIL]", sanitized)
        sanitized = self.PHONE_RE.sub("[REDACTED_PHONE]", sanitized)
        sanitized = self.LONG_ID_RE.sub("[REDACTED_ID]", sanitized)
        sanitized = re.sub(r"\s+", " ", sanitized).strip()
        return sanitized[:max_chars]

    def sanitize_email_for_summarization(self, email: Dict[str, Any]) -> Dict[str, Any]:
        sender = str(email.get("sender", ""))
        subject = str(email.get("subject", ""))
        body = str(email.get("body", ""))
        # We preserve sender separately because it is useful for draft addressing,
        # but the body/subject given to the LLM are sanitized and truncated.
        return {
            "id": email.get("id"),
            "sender": sender,
            "received_at": email.get("received_at"),
            "subject": self.sanitize_text(subject, max_chars=220),
            "body": self.sanitize_text(body, max_chars=1400),
        }

    def filter_and_sanitize_emails(self, emails: List[Dict[str, Any]]) -> Dict[str, Any]:
        kept: List[Dict[str, Any]] = []
        filtered: List[Dict[str, Any]] = []
        raw_chars = 0
        sanitized_chars = 0

        for email in emails:
            raw_text = f"{email.get('subject', '')} {email.get('body', '')}"
            raw_chars += len(raw_text)
            ignore, reason = self.should_ignore_email(email)
            if ignore:
                filtered.append({"subject": email.get("subject"), "reason": reason})
                continue
            sanitized = self.sanitize_email_for_summarization(email)
            sanitized_chars += len(str(sanitized.get("subject", ""))) + len(str(sanitized.get("body", "")))
            kept.append(sanitized)

        reduction = 0.0
        if raw_chars:
            reduction = round(100.0 * (1.0 - (sanitized_chars / raw_chars)), 1)

        return {
            "kept": kept,
            "filtered": filtered,
            "raw_chars": raw_chars,
            "sanitized_chars": sanitized_chars,
            "estimated_reduction_percent": reduction,
        }
