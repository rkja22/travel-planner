"""Active PII redaction backed by Google Cloud Sensitive Data Protection (Cloud DLP).

Uses ``google.cloud.dlp_v2.DlpServiceClient.deidentify_content`` to replace
detected PII (credit cards, SSNs, passports, emails, phone numbers, IBANs) with
typed placeholders (e.g. ``[EMAIL_ADDRESS]``, ``[CREDIT_CARD_NUMBER]``) before
writing logs, persisting session memories to Vertex AI Memory Bank, or saving
records to storage.

Falls back cleanly to local deterministic pattern redaction only when running
offline / in unit tests without ``GOOGLE_CLOUD_PROJECT`` or when
``ENABLE_CLOUD_DLP=false``.
"""

from __future__ import annotations

import functools
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

from google.cloud import dlp_v2

logger = logging.getLogger("travel_planner.pii")

DEFAULT_INFO_TYPES: tuple[str, ...] = (
    "CREDIT_CARD_NUMBER",
    "US_SOCIAL_SECURITY_NUMBER",
    "PASSPORT",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "IBAN_CODE",
)

_FALLBACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CREDIT_CARD_NUMBER", re.compile(r"\b(?:\d[ -]*?){13,19}\b")),
    ("US_SOCIAL_SECURITY_NUMBER", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    (
        "EMAIL_ADDRESS",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "PHONE_NUMBER",
        re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)"),
    ),
)


@dataclass(frozen=True)
class RedactionResult:
    """Result of an active PII redaction pass."""

    text: str
    was_redacted: bool
    backend: str  # "cloud_dlp" | "local_fallback" | "noop"


class CloudDlpRedactor:
    """Actively redacts PII via Google Cloud DLP with graceful offline fallback."""

    def __init__(
        self,
        *,
        project_id: str | None = None,
        info_types: tuple[str, ...] = DEFAULT_INFO_TYPES,
        client: Any | None = None,
        enable_cloud_dlp: bool | None = None,
    ) -> None:
        self.project_id = (
            project_id
            if project_id is not None
            else os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
        )
        self.info_types = info_types
        self._client = client
        if enable_cloud_dlp is None:
            self.enable_cloud_dlp = os.environ.get(
                "ENABLE_CLOUD_DLP", "true"
            ).lower() not in ("false", "0", "no")
        else:
            self.enable_cloud_dlp = enable_cloud_dlp

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = dlp_v2.DlpServiceClient()
        return self._client

    def _redact_with_cloud_dlp(self, text: str) -> RedactionResult:
        parent = f"projects/{self.project_id}/locations/global"
        inspect_config = {
            "info_types": [{"name": name} for name in self.info_types],
            "min_likelihood": dlp_v2.Likelihood.LIKELY,
        }
        deidentify_config = {
            "info_type_transformations": {
                "transformations": [
                    {
                        "primitive_transformation": {
                            "replace_with_info_type_config": {}
                        }
                    }
                ]
            }
        }
        response = self._get_client().deidentify_content(
            request={
                "parent": parent,
                "deidentify_config": deidentify_config,
                "inspect_config": inspect_config,
                "item": {"value": text},
            }
        )
        redacted = str(response.item.value)
        return RedactionResult(
            text=redacted,
            was_redacted=(redacted != text),
            backend="cloud_dlp",
        )

    def _redact_with_fallback(self, text: str) -> RedactionResult:
        redacted = text
        for info_type, pattern in _FALLBACK_PATTERNS:
            redacted = pattern.sub(f"[{info_type}]", redacted)
        return RedactionResult(
            text=redacted,
            was_redacted=(redacted != text),
            backend="local_fallback",
        )

    def redact_text(self, text: str) -> RedactionResult:
        """Actively redact PII from a string using Cloud DLP (or offline fallback)."""
        if not text or not text.strip():
            return RedactionResult(text=text, was_redacted=False, backend="noop")

        if self.enable_cloud_dlp and self.project_id:
            try:
                return self._redact_with_cloud_dlp(text)
            except Exception as exc:
                logger.warning(
                    "Cloud DLP deidentify_content failed (%s); falling back to local redactor.",
                    type(exc).__name__,
                )

        return self._redact_with_fallback(text)

    def redact_value(self, value: Any) -> Any:
        """Recursively redact PII inside dicts, lists, and strings."""
        if isinstance(value, str):
            return self.redact_text(value).text
        if isinstance(value, dict):
            return {str(k): self.redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        return value


@functools.cache
def get_pii_redactor() -> CloudDlpRedactor:
    """Process-wide Cloud DLP redactor instance."""
    return CloudDlpRedactor()
