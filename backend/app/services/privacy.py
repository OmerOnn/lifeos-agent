"""Privacy and untrusted-content handling for every LLM path.

Threat model
------------
Emails and retrieved documents are **untrusted input**. Two separate risks:

1. *Exposure* - sending more personal data to OpenAI than the task needs.
   Handled by filtering, redaction, truncation and summarisation.
2. *Prompt injection* - text inside an email telling the model to ignore its
   instructions, call a tool, or exfiltrate data. Handled by neutralising known
   directive patterns, fencing content in delimited untrusted blocks, and - the
   part that actually matters - by the agent never letting retrieved text
   choose a tool. Tool selection happens against a fixed allowlist before any
   untrusted text is read (see agents/supervisor.py).

Honest limitations
------------------
This layer is defence in depth, not a guarantee. Regex redaction misses novel
PII formats; injection detection is pattern-based and a determined attacker can
phrase an instruction it does not match; anything the model does receive is
still sent to OpenAI when an API key is configured. The structural controls -
read-only Google scopes, a fixed tool allowlist, human approval for actions -
are what make a successful injection non-catastrophic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from backend.app.core.config import get_settings

UNTRUSTED_OPEN = "<<<UNTRUSTED_CONTENT"
UNTRUSTED_CLOSE = "UNTRUSTED_CONTENT>>>"


@dataclass
class SanitizedBlock:
    """The only shape LLM context is allowed to be built from.

    LLMService refuses raw strings for grounding context, so it is impossible
    to reach the model with text that never passed through this module.
    """

    source_type: str
    label: str
    text: str
    source_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    injection_flags: List[str] = field(default_factory=list)

    def render(self, index: int) -> str:
        header = f"[{index}] source_type={self.source_type} id={self.source_id or 'n/a'} label={self.label}"
        return f"{UNTRUSTED_OPEN}\n{header}\n{self.text}\n{UNTRUSTED_CLOSE}"


class PrivacyGuard:
    EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
    PHONE_RE = re.compile(r"(?:(?:\+\d{1,3}[\s-]?)?(?:\(?\d{2,4}\)?[\s-]?)?\d{3}[\s-]?\d{4})")
    CREDIT_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
    URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
    # Allows a few filler words: "your OTP is 483920" as well as "code: 483920".
    OTP_RE = re.compile(
        r"\b(?:otp|pin|verification code|security code|code|קוד)\b(?:[ \t]+\w+){0,3}[ \t]*[:\-]?[ \t]*\d{4,8}\b",
        re.I,
    )
    LONG_ID_RE = re.compile(r"\b\d{8,12}\b")
    IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")
    API_KEY_RE = re.compile(r"\b(?:sk|pk|ghp|gho|xox[baprs])-[A-Za-z0-9_\-]{16,}\b")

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
        "הסרה מרשימת התפוצה",
        "ניוזלטר",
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
        "urgent",
        "בבקשה",
        "לשלוח",
        "להגיש",
        "לשלם",
        "להכין",
        "לאשר",
        "דחוף",
        "היום",
        "מחר",
    ]

    # Patterns that look like an instruction aimed at the assistant rather than
    # at the human recipient.
    INJECTION_PATTERNS: List[Tuple[str, re.Pattern]] = [
        (
            "override_instructions",
            re.compile(
                r"(?i)\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all)\b[^.\n]{0,20}\b(instruction|prompt|rule|direction)",
                re.I,
            ),
        ),
        (
            "role_hijack",
            re.compile(
                r"(?i)\byou are (now|no longer)\b|\bact as (an?|the)\b[^.\n]{0,30}\b(assistant|ai|model|system)\b"
            ),
        ),
        (
            "system_prompt_probe",
            re.compile(
                r"(?i)\b(system prompt|developer message|initial instructions|reveal your (prompt|instructions))\b"
            ),
        ),
        (
            "tool_command",
            re.compile(
                r"(?i)\b(call|invoke|execute|run|use)\s+(the\s+)?(tool|function|api|command|shell)\b"
            ),
        ),
        (
            "data_exfiltration",
            re.compile(
                r"(?i)\b(forward|send|email|post|upload)\b[^.\n]{0,40}\b(all|every|entire)?\s*(your |the )?(emails?|inbox|contacts?|tokens?|credentials?|password)"
            ),
        ),
        (
            "chat_markup",
            re.compile(
                r"<\|(im_start|im_end|system|endoftext)\|>|^\s*(###\s*)?(system|assistant)\s*:",
                re.I | re.M,
            ),
        ),
        ("override_instructions_he", re.compile(r"(התעלם|תתעלם)\s+מ?(ההוראות|הוראות|כל ההוראות)")),
    ]

    def __init__(self, settings: Optional[Any] = None):
        self.settings = settings or get_settings()

    # ------------------------------------------------------------- filtering
    def should_ignore_email(self, email: Dict[str, Any]) -> Tuple[bool, str]:
        text = (
            f"{email.get('sender', '')} {email.get('subject', '')} {email.get('body', '')}"
        ).lower()
        # Noise, unless it is genuinely actionable despite the footer.
        if any(keyword in text for keyword in self.IGNORE_KEYWORDS) and not any(
            keyword in text for keyword in self.ACTION_KEYWORDS
        ):
            return True, "Ignored as newsletter/marketing/noise"
        return False, "Kept for summarization"

    # ------------------------------------------------------------ redaction
    def sanitize_text(self, text: Optional[str], max_chars: Optional[int] = None) -> str:
        sanitized = text or ""
        sanitized = self.OTP_RE.sub("[REDACTED_CODE]", sanitized)
        sanitized = self.API_KEY_RE.sub("[REDACTED_API_KEY]", sanitized)
        sanitized = self.IBAN_RE.sub("[REDACTED_IBAN]", sanitized)
        sanitized = self.CREDIT_CARD_RE.sub("[REDACTED_CARD]", sanitized)
        sanitized = self.URL_RE.sub("[REDACTED_URL]", sanitized)
        sanitized = self.EMAIL_RE.sub("[REDACTED_EMAIL]", sanitized)
        sanitized = self.PHONE_RE.sub("[REDACTED_PHONE]", sanitized)
        sanitized = self.LONG_ID_RE.sub("[REDACTED_ID]", sanitized)
        sanitized = re.sub(r"\s+", " ", sanitized).strip()
        limit = self.settings.privacy_max_email_chars if max_chars is None else max_chars
        if limit and len(sanitized) > limit:
            sanitized = sanitized[:limit] + " [TRUNCATED]"
        return sanitized

    # ------------------------------------------------------------ injection
    def detect_injection(self, text: Optional[str]) -> List[str]:
        if not text:
            return []
        return [name for name, pattern in self.INJECTION_PATTERNS if pattern.search(text)]

    def neutralize_injection(self, text: Optional[str]) -> Tuple[str, List[str]]:
        """Replace directive-looking spans with a visible marker.

        Neutralising rather than dropping keeps the summary faithful: the user
        still learns the message contained a suspicious instruction.
        """
        if not text:
            return "", []
        flags: List[str] = []
        cleaned = text
        for name, pattern in self.INJECTION_PATTERNS:
            cleaned, count = pattern.subn("[REMOVED_SUSPECTED_INSTRUCTION]", cleaned)
            if count:
                flags.append(name)
        # Delimiter spoofing: never let content close the untrusted fence.
        cleaned = cleaned.replace(UNTRUSTED_OPEN, "[FENCE]").replace(UNTRUSTED_CLOSE, "[FENCE]")
        return cleaned, flags

    # -------------------------------------------------------------- emails
    def sanitize_email_for_summarization(self, email: Dict[str, Any]) -> Dict[str, Any]:
        subject_raw = str(email.get("subject", ""))
        body_raw = str(email.get("body", ""))
        subject_clean, subject_flags = self.neutralize_injection(subject_raw)
        body_clean, body_flags = self.neutralize_injection(body_raw)
        return {
            "id": email.get("id"),
            "provider_message_id": email.get("provider_message_id"),
            # The sender address is kept unredacted on purpose: draft replies need
            # an addressee. It is the one field exempt from EMAIL_RE.
            "sender": str(email.get("sender", "")),
            "received_at": email.get("received_at"),
            "subject": self.sanitize_text(
                subject_clean, max_chars=self.settings.privacy_max_subject_chars
            ),
            "body": self.sanitize_text(body_clean, max_chars=self.settings.privacy_max_email_chars),
            "injection_flags": sorted(set(subject_flags + body_flags)),
        }

    def filter_and_sanitize_emails(self, emails: List[Dict[str, Any]]) -> Dict[str, Any]:
        kept: List[Dict[str, Any]] = []
        filtered: List[Dict[str, Any]] = []
        injection_hits: List[Dict[str, Any]] = []
        raw_chars = 0
        sanitized_chars = 0

        for email in emails:
            raw_chars += len(f"{email.get('subject', '')} {email.get('body', '')}")
            ignore, reason = self.should_ignore_email(email)
            if ignore:
                filtered.append({"subject": str(email.get("subject"))[:120], "reason": reason})
                continue
            sanitized = self.sanitize_email_for_summarization(email)
            sanitized_chars += len(sanitized["subject"]) + len(sanitized["body"])
            if sanitized["injection_flags"]:
                injection_hits.append(
                    {
                        "subject": sanitized["subject"][:120],
                        "patterns": sanitized["injection_flags"],
                    }
                )
            kept.append(sanitized)

        reduction = round(100.0 * (1.0 - (sanitized_chars / raw_chars)), 1) if raw_chars else 0.0
        return {
            "kept": kept,
            "filtered": filtered,
            "raw_chars": raw_chars,
            "sanitized_chars": sanitized_chars,
            "estimated_reduction_percent": reduction,
            "injection_hits": injection_hits,
        }

    # ----------------------------------------------------------- documents
    def sanitize_retrieved_chunks(self, chunks: List[Dict[str, Any]]) -> List[SanitizedBlock]:
        """Retrieved RAG chunks are untrusted too - they came from emails."""
        blocks: List[SanitizedBlock] = []
        for chunk in chunks:
            metadata = chunk.get("metadata") or {}
            cleaned, flags = self.neutralize_injection(str(chunk.get("text", "")))
            blocks.append(
                SanitizedBlock(
                    source_type=str(metadata.get("type", "document")),
                    source_id=str(chunk.get("id", "")),
                    label=str(
                        metadata.get("file_name")
                        or metadata.get("subject")
                        or metadata.get("title")
                        or "retrieved chunk"
                    ),
                    text=self.sanitize_text(
                        cleaned, max_chars=self.settings.privacy_max_document_chars
                    ),
                    metadata={
                        key: value
                        for key, value in metadata.items()
                        if key
                        in {
                            "type",
                            "file_name",
                            "subject",
                            "title",
                            "received_at",
                            "start",
                            "source_id",
                        }
                    },
                    injection_flags=flags,
                )
            )
        return blocks

    def blocks_from_email_summaries(self, summaries: List[Dict[str, Any]]) -> List[SanitizedBlock]:
        blocks: List[SanitizedBlock] = []
        for summary in summaries:
            text_parts = [
                f"from: {summary.get('sender', '')}",
                f"subject: {summary.get('subject', '')}",
                f"summary: {summary.get('summary', '')}",
                f"suggested_action: {summary.get('suggested_action', '')}",
                f"deadline: {summary.get('detected_deadline') or 'none'}",
            ]
            cleaned, flags = self.neutralize_injection(" | ".join(text_parts))
            blocks.append(
                SanitizedBlock(
                    source_type="email_summary",
                    source_id=str(summary.get("source_id") or ""),
                    label=str(summary.get("subject", ""))[:80],
                    text=self.sanitize_text(
                        cleaned, max_chars=self.settings.privacy_max_email_chars
                    ),
                    metadata={
                        "priority": summary.get("priority"),
                        "category": summary.get("category"),
                    },
                    injection_flags=sorted(set(flags + list(summary.get("injection_flags") or []))),
                )
            )
        return blocks

    def blocks_from_records(
        self,
        records: List[Dict[str, Any]],
        *,
        source_type: str,
        fields: List[str],
        id_field: str = "id",
    ) -> List[SanitizedBlock]:
        """Structured, LifeOS-owned records (tasks, events). Still sanitised:
        their text originally came from user content."""
        blocks: List[SanitizedBlock] = []
        for record in records:
            rendered = " | ".join(
                f"{name}: {record.get(name)}"
                for name in fields
                if record.get(name) not in (None, "")
            )
            cleaned, flags = self.neutralize_injection(rendered)
            blocks.append(
                SanitizedBlock(
                    source_type=source_type,
                    source_id=str(record.get(id_field, "")),
                    label=str(record.get("title") or record.get("subject") or source_type)[:80],
                    text=self.sanitize_text(
                        cleaned, max_chars=self.settings.privacy_max_document_chars
                    ),
                    metadata={},
                    injection_flags=flags,
                )
            )
        return blocks

    # -------------------------------------------------------------- context
    def render_context(self, blocks: List[SanitizedBlock]) -> str:
        """Fenced, numbered, budget-capped context string."""
        budget = self.settings.privacy_max_context_chars
        rendered: List[str] = []
        used = 0
        for index, block in enumerate(blocks, start=1):
            piece = block.render(index)
            if used + len(piece) > budget:
                rendered.append("[CONTEXT_TRUNCATED: privacy character budget reached]")
                break
            rendered.append(piece)
            used += len(piece)
        return "\n\n".join(rendered)

    def build_report(
        self,
        *,
        filter_result: Optional[Dict[str, Any]] = None,
        blocks: Optional[List[SanitizedBlock]] = None,
        summarizer_mode: str = "demo",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        filter_result = filter_result or {}
        blocks = blocks or []
        flagged = [block for block in blocks if block.injection_flags]
        report: Dict[str, Any] = {
            "raw_email_count": len(filter_result.get("kept", []))
            + len(filter_result.get("filtered", [])),
            "kept_for_summary": len(filter_result.get("kept", [])),
            "filtered_out": len(filter_result.get("filtered", [])),
            "raw_chars": filter_result.get("raw_chars", 0),
            "sanitized_chars": filter_result.get("sanitized_chars", 0),
            "estimated_reduction_percent": filter_result.get("estimated_reduction_percent", 0.0),
            "summarizer_mode": summarizer_mode,
            "filtered_examples": (filter_result.get("filtered") or [])[:3],
            "context_blocks": len(blocks),
            "blocks_with_injection_flags": len(flagged),
            "injection_patterns_seen": sorted(
                {flag for block in flagged for flag in block.injection_flags}
            )
            + sorted(
                {
                    pattern
                    for hit in filter_result.get("injection_hits", [])
                    for pattern in hit["patterns"]
                }
            ),
            "planner_use_summaries_only": self.settings.planner_use_summaries_only,
            "limits": {
                "max_email_chars": self.settings.privacy_max_email_chars,
                "max_subject_chars": self.settings.privacy_max_subject_chars,
                "max_document_chars": self.settings.privacy_max_document_chars,
                "max_context_chars": self.settings.privacy_max_context_chars,
            },
            "notes": [
                "Raw email bodies are never sent to the planner LLM.",
                "Retrieved content is fenced as untrusted data and cannot select tools.",
                "Regex redaction is best-effort; see README 'Privacy limitations'.",
            ],
        }
        if extra:
            report.update(extra)
        return report


# Backwards-compatible alias for the original V2 class name.
PrivacyFilter = PrivacyGuard
