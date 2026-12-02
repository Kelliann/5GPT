"""Secret detection and redaction for prompts, logs, and tool traces."""

from __future__ import annotations

import re


_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:authorization\s*:\s*bearer|bearer)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\bauthorization\s*:\s*basic\s+[A-Za-z0-9+/=]{12,}"),
    re.compile(
        r"""(?i)\b[a-z0-9_-]*(?:api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|password|passwd|passphrase|pwd|secret|token|credential(?:s)?|private[\s_-]?key|pin)[a-z0-9_-]*\b\s*[:=]\s*(?:["'`][^\r\n"'`]{4,}["'`]|[^\s,;]{4,})"""
    ),
    re.compile(
        r"""(?i)\b(?:(?:my|mon|ma|mes)\s+)?(?:password|passwd|passphrase|pwd|mot\s+de\s+passe|api[\s_-]?key|clé\s+(?:api|privée))\s+(?:is|est)\s+(?:["'`][^\r\n"'`]{4,}["'`]|[^\s,;]{4,})"""
    ),
    re.compile(
        r"\b(?:sk-or-v1-|sk-ant-|sk-proj-|ghp_|github_pat_|gho_|ghu_|ghs_|ghr_|glpat-|AKIA|AIza|xox[baprs]-|xapp-|sk_live_|rk_live_)[A-Za-z0-9_-]{8,}\b"
    ),
    re.compile(r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"),
)

_PRIVATE_INFORMATION_PATTERNS = (
    re.compile(r"(?i)(?<![\w.+-])[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}(?![\w.-])"),
    re.compile(r"(?<!\d)(?:\+33[ .-]?(?:\(0\)[ .-]?)?|0)[1-9](?:[ .-]?\d{2}){4}(?!\d)"),
    re.compile(r"(?<!\d)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)"),
    re.compile(r"(?<!\w)\+\d{1,3}(?:[ .()-]*\d){7,14}(?!\d)"),
)
_PAYMENT_CARD_PATTERN = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def contains_secret(value: str) -> bool:
    return any(pattern.search(value) for pattern in _SECRET_PATTERNS)


def _contains_payment_card_number(value: str) -> bool:
    for match in _PAYMENT_CARD_PATTERN.finditer(value):
        digits = "".join(character for character in match.group() if character.isdigit())
        if not 13 <= len(digits) <= 19:
            continue
        checksum = 0
        for index, character in enumerate(reversed(digits)):
            digit = int(character)
            if index % 2:
                digit *= 2
                if digit > 9:
                    digit -= 9
            checksum += digit
        if checksum % 10 == 0:
            return True
    return False


def contains_private_information(value: str) -> bool:
    return (
        contains_secret(value)
        or any(pattern.search(value) for pattern in _PRIVATE_INFORMATION_PATTERNS)
        or _contains_payment_card_number(value)
    )


def redact_secrets(value: str) -> str:
    cleaned = value
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned
