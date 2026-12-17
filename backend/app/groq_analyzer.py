"""The LLM analyzer: Groq behind the Analyzer protocol (docs/spec.md "LLM analyzer (Groq)").

source_text -> pseudonymize once -> chunks -> findings per chunk (structured output) ->
restore placeholders -> quote verification -> merge -> email from the verified high and
medium findings -> AnalysisResult. Any provider or validation error raises, so the runner
applies the normal failure rule ("keep until success").
"""

import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from app import telemetry
from app.analyzer import NO_INPUT_IN_ERRORS, AnalysisResult, EmailDraftContent, FindingDraft, RunSuperseded
from app.chunking import DEFAULT_MAX_CHARS, chunk_text
from app.groq_client import GroqResult, strict_json_schema
from app.models import RiskCategory, RiskLevel
from app.prompts import EMAIL_SYSTEM_PROMPT, FINDINGS_SYSTEM_PROMPT
from app.pseudonymize import PlaceholderMap, pseudonymize, restore
from app.quotes import locate_quote

logger = logging.getLogger(__name__)


class JsonCompletion(Protocol):
    def complete_json(self, messages: list[dict[str, str]], schema_name: str, schema: dict[str, Any]) -> GroqResult: ...


class FindingsOutput(BaseModel):
    model_config = NO_INPUT_IN_ERRORS

    findings: list[FindingDraft]


class _RawFindings(BaseModel):
    """The answer's shape only; each finding is validated on its own (_valid_drafts)."""

    model_config = NO_INPUT_IN_ERRORS

    findings: list[Any]


FINDINGS_SCHEMA = strict_json_schema(FindingsOutput)
EMAIL_SCHEMA = strict_json_schema(EmailDraftContent)


@dataclass(frozen=True)
class VerifiedFinding:
    """A finding whose quote was found; `sent` is the pseudonymized version for the email."""

    finding: FindingDraft
    sent: FindingDraft


class GroqAnalyzer:
    def __init__(self, client: JsonCompletion, max_chunk_chars: int = DEFAULT_MAX_CHARS,
                 findings_prompt: str = FINDINGS_SYSTEM_PROMPT):
        self._client = client
        self._max_chunk_chars = max_chunk_chars
        self._findings_prompt = findings_prompt  # the eval swaps in other prompt versions

    def analyze(self, source_text: str, is_current: Callable[[], bool] | None = None) -> AnalysisResult:
        guard = _Guard(is_current)
        with telemetry.span("analysis.pseudonymize", **{"source.chars": len(source_text)}):
            text, mapping = pseudonymize(source_text)
        # The limit applies to the source text: placeholders can be longer than the names they replace, and a
        # contract that fits must not spill into a second chunk because of them.
        chunk_chars = max(self._max_chunk_chars, len(text)) if len(source_text) <= self._max_chunk_chars \
            else self._max_chunk_chars
        chunks = chunk_text(text, chunk_chars)
        drafts = []
        for index, chunk in enumerate(chunks):
            guard()
            with telemetry.span("analysis.chunk", **{"chunk.index": index, "chunk.total": len(chunks), "chunk.chars": len(chunk)}):
                drafts += self._findings(chunk, index, len(chunks))
        with telemetry.span("analysis.verify_quotes", **{"findings.returned": len(drafts)}) as verifying:
            verified = _deduplicate(_verify(drafts, mapping, source_text))
            verifying.set_attribute("findings.kept", len(verified))
        serious = [v for v in verified if v.finding.risk_level != RiskLevel.LOW]
        if serious:
            with telemetry.span("analysis.email", **{"findings.serious": len(serious)}):
                email = self._email(serious, mapping, guard)
        else:
            email = None
        logger.info(
            "Groq analysis: %d chunks, %d findings returned, %d kept, email: %s",
            len(chunks), len(drafts), len(verified), email is not None,
        )
        return AnalysisResult(findings=[v.finding for v in verified], email_draft=email)

    def _findings(self, chunk: str, index: int, total: int) -> list[FindingDraft]:
        header = f"Contract text, part {index + 1} of {total}:\n\n" if total > 1 else "Contract text:\n\n"
        messages = [
            {"role": "system", "content": self._findings_prompt},
            {"role": "user", "content": f"{header}<contract>\n{_neutralize_tags(chunk)}\n</contract>"},
        ]
        result = self._client.complete_json(messages, "contract_findings", FINDINGS_SCHEMA)
        return _valid_drafts(_RawFindings.model_validate(result.content).findings)

    def _email(self, serious: list[VerifiedFinding], mapping: PlaceholderMap,
               guard: Callable[[], None]) -> EmailDraftContent:
        issues = [
            {
                "clause": v.sent.quoted_text,
                "explanation": v.sent.explanation,
                "proposed_change": v.sent.suggested_change,
            }
            for v in serious
        ]
        messages = [
            {"role": "system", "content": EMAIL_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(issues, ensure_ascii=False, indent=2)},
        ]
        for attempt in (1, 2):  # the model sometimes invents a placeholder; one more answer usually fixes it
            guard()
            result = self._client.complete_json(messages, "client_email", EMAIL_SCHEMA)
            email = EmailDraftContent.model_validate(result.content)
            subject, unknown_subject = restore(email.subject, mapping)
            body, unknown_body = restore(email.body, mapping)
            unknown = unknown_subject + unknown_body
            if not unknown:
                return EmailDraftContent(subject=subject, body=body)
            logger.warning("Email attempt %d: %d unknown placeholders", attempt, len(set(unknown)))
        raise ValueError("The email contains placeholders that cannot be restored")


class _Guard:
    """Raises RunSuperseded when the run is no longer current; without a check it never does."""

    def __init__(self, is_current: Callable[[], bool] | None):
        self._is_current = is_current

    def __call__(self) -> None:
        if self._is_current is not None and not self._is_current():
            raise RunSuperseded()


_CONTRACT_TAG = re.compile(r"<\s*/?\s*contract\s*>", re.IGNORECASE)


def _neutralize_tags(chunk: str) -> str:
    """Contract text cannot close the <contract> frame early (security finding MR-3)."""
    return _CONTRACT_TAG.sub("[contract tag]", chunk)


def _valid_drafts(items: list[Any]) -> list[FindingDraft]:
    """Findings that pass validation; an invalid one (an overlong field, an unknown category)
    is dropped and logged, so it does not fail the whole analysis."""
    drafts = []
    for item in items:
        try:
            drafts.append(FindingDraft.model_validate(item))
        except ValidationError:
            logger.info("Dropped a %s finding: invalid_finding", _category_name(item))
            telemetry.record_finding_dropped("invalid_finding")
    return drafts


def _category_name(item: Any) -> str:
    """The category for a log line, only when it is a known one: model output is not logged."""
    category = item.get("category") if isinstance(item, dict) else None
    return category if category in {c.value for c in RiskCategory} else "unknown"


def _verify(drafts: Iterable[FindingDraft], mapping: PlaceholderMap, source_text: str) -> list[VerifiedFinding]:
    """Restore placeholders and keep findings whose quote occurs in the source text.

    The kept quote is the matching slice of the source text, so the stored finding shows
    the contract's own wording and its offsets slice back to it exactly.
    """
    kept = []
    for draft in drafts:
        restored, unknown = {}, []
        for field_name in ("quoted_text", "explanation", "suggested_change"):
            restored[field_name], missing = restore(getattr(draft, field_name), mapping)
            unknown += missing
        if unknown:
            logger.info("Dropped a %s finding: placeholder_not_restored", draft.category.value)
            telemetry.record_finding_dropped("placeholder_not_restored")
            continue
        start, end = locate_quote(source_text, restored["quoted_text"])
        if start is None:
            logger.info("Dropped a %s finding: quote_not_found", draft.category.value)
            telemetry.record_finding_dropped("quote_not_found")
            continue
        restored["quoted_text"] = source_text[start:end]
        try:
            # Restored values can be longer than the placeholders the limits were checked on.
            finding = FindingDraft.model_validate({**draft.model_dump(), **restored})
        except ValidationError:
            logger.info("Dropped a %s finding: invalid_after_restore", draft.category.value)
            telemetry.record_finding_dropped("invalid_after_restore")
            continue
        kept.append(VerifiedFinding(finding=finding, sent=draft))
    return kept


def _deduplicate(findings: list[VerifiedFinding]) -> list[VerifiedFinding]:
    """Drop exact duplicate quotes (the first finding wins)."""
    seen: set[str] = set()
    unique = []
    for item in findings:
        if item.finding.quoted_text not in seen:
            seen.add(item.finding.quoted_text)
            unique.append(item)
    return unique
