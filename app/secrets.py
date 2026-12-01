"""Secret detection and redaction for prompts, logs, and tool traces."""

from __future__ import annotations

import re


_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:authorization\s*:\s*bearer|bearer)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b[a-z0-9_-]*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd|secret)[a-z0-9_-]*\b\s*[:=]\s*[^\s,;]{4,}"),
    re.compile(r"\b(?:sk-or-v1-|sk-ant-|sk-proj-|ghp_|github_pat_|AKIA|AIza|xox[baprs]-)[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"),
)


def contains_secret(value: str) -> bool:
    return any(pattern.search(value) for pattern in _SECRET_PATTERNS)


def redact_secrets(value: str) -> str:
    cleaned = value
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned
