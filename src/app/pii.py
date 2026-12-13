"""Personal data (PII), secret and Azure ID masking: one gate in front of the model, the chat history and the logs.

Rules only (always on, no cost, no outside calls): secrets (keys, connection strings, SAS signatures,
tokens, private keys), Azure IDs (tenant, subscription, app and object IDs, *.onmicrosoft.com
domains), emails, phone numbers, card numbers (Luhn-checked), Aadhaar, PAN, and optionally IP
addresses. Each is replaced with a label such as [EMAIL], so the model still knows what kind of value
was there ("the customer's email bounced").

People's names and street addresses are NOT masked: that needs a language model (for example Azure
AI Language or Presidio) and is planned as a separate feature.
"""
import hashlib
import hmac
import logging
import os
import re

log = logging.getLogger("chatbot.pii")

PII_MASKING = os.environ.get("PII_MASKING", "true").lower() == "true"
MASK_IP_ADDRESSES = os.environ.get("PII_MASK_IP_ADDRESSES", "false").lower() == "true"  # IPs often needed to troubleshoot

# ---------------------------------------------------------------------------
# Reading text files
# ---------------------------------------------------------------------------
def decode_text(data: bytes) -> str:
    """Read a text file whatever its encoding. Tickets exported from Windows tools are often UTF-16
    (two bytes per letter); read as UTF-8 they show a blank between every letter, and the masking
    rules can't see an email or ID in them. Handles UTF-8 (with or without BOM), UTF-16 (with or
    without BOM) and older Windows text (cp1252)."""
    if not data:
        return ""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", errors="replace")
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", errors="replace")
    sample = data[:4000]
    if len(sample) >= 4 and sample.count(0) > len(sample) // 5:      # UTF-16 without a BOM
        even_zeros = sample[0::2].count(0)
        odd_zeros = sample[1::2].count(0)
        return data.decode("utf-16-be" if even_zeros > odd_zeros else "utf-16-le", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


# ---------------------------------------------------------------------------
# Layer 1: rules
# ---------------------------------------------------------------------------
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
_AADHAAR = re.compile(r"(?<![\w-])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\w-])")
# Long plain numbers are common in our data (16-digit ticket numbers, 12-digit request IDs), so card
# and Aadhaar numbers are only masked when written in groups (4111 1111 1111 1111, 4821-7365-9012)
# or when a word just before them says what they are.
_GROUPED = re.compile(r"\d{4}[ -]\d{4}[ -]\d{4}")
_CARD_CONTEXT = re.compile(r"(?i)(card|visa|master ?card|amex|rupay|credit|debit|cc ?no|payment)[^\n]{0,20}$")
_AADHAAR_CONTEXT = re.compile(r"(?i)(aadhaa?r|uidai|\buid)[^\n]{0,20}$")
_FILE_EXTENSION = re.compile(r"\.[A-Za-z0-9]{2,5}\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_PHONE = re.compile(
    r"(?<![\w+-])(?:"
    r"\+\d{1,3}[ -]?(?:\(?\d{1,4}\)?[ -]?)?\d{2,5}(?:[ -]?\d{2,5}){1,3}"   # international: +91 98765 43210
    r"|[6-9]\d{4}[ -]?\d{5}"                                                  # Indian mobile: 98765 43210
    r"|\(\d{3}\)[ -]?\d{3}[ -]\d{4}|\d{3}-\d{3}-\d{4}"                         # US: (555) 123-4567
    r")(?![\w-])"
)
_IPV4 = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")


def _luhn_ok(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return 13 <= len(digits) <= 19 and total % 10 == 0


# Secrets: replaced first, because connection strings and URLs also contain other patterns
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_KEY_VALUE = re.compile(   # AccountKey=..., SharedAccessKey=..., Password=..., client_secret: "..."
    r"(?i)\b(account ?key|shared ?access ?key|access ?key|primary ?key|secondary ?key|api[_ -]?key|"
    r"client[_ ]?secret|password|pwd|passwd|secret)(\s*[=:]\s*\"?)([^\s;\"',&]{6,})")
_SAS_SIG = re.compile(r"(?i)([?&]sig=)[^&\s\"']+")
_GITHUB_TOKEN = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")
_ENTRA_SECRET = re.compile(r"(?<![\w~.-])[A-Za-z0-9_~.-]{3}\dQ~[A-Za-z0-9_~.-]{31,34}(?![\w~.-])")
_STORAGE_KEY = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{86}==")

# Azure identifiers: tenant, subscription, app and object IDs are GUIDs
_GUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_TENANT_DOMAIN = re.compile(r"\b[A-Za-z0-9-]+\.onmicrosoft\.com\b", re.I)
_ID_CONTEXT = [   # words just before a GUID that tell us what it is
    ("SUBSCRIPTION_ID", re.compile(r"(?i)(/subscriptions/|subscription)[^\n]{0,25}$")),
    ("TENANT_ID", re.compile(r"(?i)(tenant|directory)[^\n]{0,25}$")),
    ("APP_ID", re.compile(r"(?i)(client|app(lication)?)[ _-]?id[^\n]{0,15}$")),
    ("OBJECT_ID", re.compile(r"(?i)(object|principal)[ _-]?id[^\n]{0,15}$")),
]
MASK_AZURE_IDS = os.environ.get("PII_MASK_AZURE_IDS", "true").lower() == "true"
# Fingerprint key: the same ID gets the same short suffix in every text, so the model can tell two
# IDs apart, but the suffix can't be turned back into the ID. Set PII_LABEL_KEY to keep suffixes
# the same across restarts; otherwise a random key is made at start-up.
_LABEL_KEY = (os.environ.get("PII_LABEL_KEY") or os.urandom(16).hex()).encode()


def _fingerprint(value: str) -> str:
    return hmac.new(_LABEL_KEY, value.lower().encode(), hashlib.sha256).hexdigest()[:4]


def _label_guid(text: str, match: re.Match, context: str = "") -> str:
    before = (context + text[:match.start()])[-40:]
    kind = next((name for name, pattern in _ID_CONTEXT if pattern.search(before)), "AZURE_ID")
    return f"[{kind}-{_fingerprint(match.group())}]"


def mask_secrets_and_ids(text: str, context: str = "") -> str:
    text = _PRIVATE_KEY.sub("[PRIVATE_KEY]", text)
    text = _JWT.sub("[TOKEN]", text)
    text = _SAS_SIG.sub(r"\1[SECRET]", text)
    text = _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}[SECRET]", text)
    text = _GITHUB_TOKEN.sub("[SECRET]", text)
    text = _ENTRA_SECRET.sub("[SECRET]", text)
    text = _STORAGE_KEY.sub("[SECRET]", text)
    if MASK_AZURE_IDS:
        text = _GUID.sub(lambda m: m.group() if _is_file_name(m) else _label_guid(m.string, m, context), text)
        text = _TENANT_DOMAIN.sub(lambda m: f"[TENANT_DOMAIN-{_fingerprint(m.group())}]", text)
    return text


def _before(m: re.Match, context: str) -> str:
    return (context + m.string[:m.start()])[-40:]


def _is_file_name(m: re.Match) -> bool:
    return bool(_FILE_EXTENSION.match(m.string, m.end()))


def _is_id_number(m: re.Match, context_words: re.Pattern, context: str) -> bool:
    if _is_file_name(m):
        return False
    return bool(_GROUPED.search(m.group())) or bool(context_words.search(_before(m, context)))


def _is_card(m: re.Match, context: str) -> bool:
    return _luhn_ok(m.group()) and _is_id_number(m, _CARD_CONTEXT, context)


def mask_rules(text: str, context: str = "") -> str:
    """Rule-based masking only (fast, free, deterministic). context: the raw text just before this
    text (used when streaming, so "Tenant ID:" in the previous chunk still labels the ID)."""
    if not PII_MASKING or not text:
        return text or ""
    text = mask_secrets_and_ids(text, context)
    text = _EMAIL.sub("[EMAIL]", text)
    text = _CARD.sub(lambda m: "[CARD]" if _is_card(m, context) else m.group(), text)
    text = _AADHAAR.sub(lambda m: "[AADHAAR]" if _is_id_number(m, _AADHAAR_CONTEXT, context) else m.group(), text)
    text = _PAN.sub("[PAN]", text)
    text = _PHONE.sub("[PHONE]", text)
    if MASK_IP_ADDRESSES:
        text = _IPV4.sub("[IP]", text)
    return text


def mask_many(texts: list[str]) -> list[str]:
    """Mask several texts with the rules (kept as a list call so callers stay simple)."""
    if not PII_MASKING:
        return list(texts)
    return [mask_rules(t) for t in texts]


def mask_text(text: str) -> str:
    return mask_many([text])[0]


# ---------------------------------------------------------------------------
# Streaming answers
# ---------------------------------------------------------------------------
def _match_spans(text: str) -> list[tuple[int, int]]:
    patterns = [_PRIVATE_KEY, _JWT, _KEY_VALUE, _SAS_SIG, _GITHUB_TOKEN, _ENTRA_SECRET, _STORAGE_KEY,
                _GUID, _TENANT_DOMAIN, _EMAIL, _CARD, _AADHAAR, _PAN, _PHONE] + ([_IPV4] if MASK_IP_ADDRESSES else [])
    return [m.span() for p in patterns for m in p.finditer(text)]


class StreamMasker:
    """Masks a streamed answer with the rules. The last _HOLD characters are kept back, and text is
    only released at a space or line break that isn't inside an email or phone number, so a value
    split across two chunks is still masked. flush() returns what's left at the end."""

    _HOLD = 120     # longer than any key, ID, email or phone number the rules look for

    def __init__(self):
        self._buffer = ""
        self._context = ""      # last raw characters already released, for ID labels

    def feed(self, chunk: str) -> str:
        self._buffer += chunk
        if not PII_MASKING:
            ready, self._buffer = self._buffer, ""
            return ready
        limit = len(self._buffer) - self._HOLD
        if limit <= 0:
            return ""
        spans = _match_spans(self._buffer)
        cut = -1
        for i in range(limit, -1, -1):
            if self._buffer[i] in " \n" and not any(a < i < b for a, b in spans):
                cut = i
                break
        if cut < 0:
            return ""
        ready, self._buffer = self._buffer[:cut + 1], self._buffer[cut + 1:]
        masked = mask_rules(ready, self._context)
        self._context = (self._context + ready)[-40:]
        return masked

    def flush(self) -> str:
        rest, self._buffer = self._buffer, ""
        return mask_rules(rest, self._context)
