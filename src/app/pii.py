"""Personal data (PII), secret and Azure ID masking: one gate in front of the model, the chat history and the logs.

Two layers:
1. Rules (always on, no cost): secrets (keys, connection strings, SAS signatures, tokens, private
   keys), Azure IDs (tenant, subscription, app and object IDs, *.onmicrosoft.com domains), emails,
   phone numbers, card numbers (Luhn-checked), Aadhaar, PAN, and optionally IP addresses. Replaced with labels such as [EMAIL], so the model still knows
   what kind of value was there ("the customer's email bounced").
2. Azure AI Language PII detection (when AZURE_LANGUAGE_ENDPOINT is set): also finds people's
   names and postal addresses, which rules can't. Called with the app's managed identity (no key).
   Results are cached per text, so a popular ticket is only sent once per app restart.

If the Language service can't be reached, the rules still run and the failure is logged
(PII_FAIL_OPEN=false makes the app hide the whole text instead).

Screenshots can't be masked here: the model reads images as they are.
"""
import hashlib
import hmac
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import httpx

log = logging.getLogger("chatbot.pii")

PII_MASKING = os.environ.get("PII_MASKING", "true").lower() == "true"
LANGUAGE_ENDPOINT = os.environ.get("AZURE_LANGUAGE_ENDPOINT", "").rstrip("/")
LANGUAGE_API_VERSION = os.environ.get("LANGUAGE_API_VERSION", "2023-04-01")
MASK_IP_ADDRESSES = os.environ.get("PII_MASK_IP_ADDRESSES", "false").lower() == "true"  # IPs often needed to troubleshoot
MIN_CONFIDENCE = float(os.environ.get("PII_MIN_CONFIDENCE", "0.8"))
PII_FAIL_OPEN = os.environ.get("PII_FAIL_OPEN", "true").lower() == "true"
LANGUAGE_MAX_CHARS = int(os.environ.get("PII_LANGUAGE_MAX_CHARS", "100000"))  # longer texts: rules only after this

_DOC_CHARS = 5000          # Language API limit is 5,120 characters per document
_DOCS_PER_REQUEST = 5
_RETRIES = 4               # retries on 429 / 5xx before giving up on a batch
_CACHE_SIZE = 2000

# Language categories we mask, and the label each becomes. Everything else (organisations,
# product names, dates, URLs) is left alone because engineers need it.
_LANGUAGE_LABELS = {
    "Person": "[PERSON]",
    "Email": "[EMAIL]",
    "PhoneNumber": "[PHONE]",
    "Address": "[ADDRESS]",
    "CreditCardNumber": "[CARD]",
    "INUniqueIdentificationNumber": "[AADHAAR]",
    "INPermanentAccount": "[PAN]",
    "USSocialSecurityNumber": "[SSN]",
    "InternationalBankingAccountNumber": "[IBAN]",
}
if MASK_IP_ADDRESSES:
    _LANGUAGE_LABELS["IPAddress"] = "[IP]"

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


# ---------------------------------------------------------------------------
# Layer 2: Azure AI Language PII detection (names, addresses)
# ---------------------------------------------------------------------------
_cache: "OrderedDict[str, str]" = OrderedDict()
_cache_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pii")
_credential = None


_token = None
_token_lock = threading.Lock()
# Counters the masking job prints in its progress lines (requests sent, and how many were throttled)
stats = {"language_requests": 0, "throttled": 0, "timeouts": 0}
_stats_lock = threading.Lock()


def _count(key: str) -> None:
    with _stats_lock:
        stats[key] += 1


def configure(credential) -> None:
    """Give the module the app's managed identity (DefaultAzureCredential)."""
    global _credential, _token
    _credential = credential
    _token = None


def _bearer() -> str:
    """One sign-in token, reused until 5 minutes before it expires. Without this, every Language
    request asked for a new token, which on a GitHub runner starts the Azure CLI each time."""
    global _token
    with _token_lock:
        if _token is None or _token.expires_on - time.time() < 300:
            _token = _credential.get_token("https://cognitiveservices.azure.com/.default")
        return _token.token


def language_enabled() -> bool:
    return PII_MASKING and bool(LANGUAGE_ENDPOINT) and _credential is not None


def _pieces(text: str) -> list[str]:
    """Split on line breaks into pieces of at most _DOC_CHARS (the API's per-document limit)."""
    out, current = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > _DOC_CHARS:
            if current:
                out.append(current)
                current = ""
            out.append(line[:_DOC_CHARS])
            line = line[_DOC_CHARS:]
        if len(current) + len(line) > _DOC_CHARS:
            out.append(current)
            current = ""
        current += line
    if current:
        out.append(current)
    return out


def _detect(pieces: list[str]) -> list[list[dict]]:
    """Call the Language API for up to _DOCS_PER_REQUEST pieces; returns the kept entities per piece."""
    token = _bearer()
    body = {
        "kind": "PiiEntityRecognition",
        "parameters": {"modelVersion": "latest", "domain": "none"},
        "analysisInput": {"documents": [{"id": str(i), "language": "en", "text": p} for i, p in enumerate(pieces)]},
    }
    for attempt in range(_RETRIES + 1):
        _count("language_requests")
        try:
            response = httpx.post(
                f"{LANGUAGE_ENDPOINT}/language/:analyze-text",
                params={"api-version": LANGUAGE_API_VERSION},
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=body,
                timeout=60,
            )
        except (httpx.TimeoutException, httpx.TransportError):
            # The service was slow to reply or the connection dropped: wait and try again
            _count("timeouts")
            if attempt < _RETRIES:
                time.sleep(2 ** (attempt + 1))
                continue
            raise
        # Too many requests or a temporary server error: wait (as long as the service asks) and retry
        if response.status_code == 429:
            _count("throttled")
        if (response.status_code == 429 or response.status_code >= 500) and attempt < _RETRIES:
            try:
                wait = float(response.headers.get("Retry-After", ""))
            except ValueError:
                wait = 2 ** (attempt + 1)
            time.sleep(min(max(wait, 1), 60))
            continue
        break
    response.raise_for_status()
    results = response.json().get("results") or {}
    found: list[list[dict]] = [[] for _ in pieces]
    for doc in results.get("documents") or []:
        found[int(doc["id"])] = [
            e for e in doc.get("entities") or []
            if e.get("category") in _LANGUAGE_LABELS and e.get("confidenceScore", 0) >= MIN_CONFIDENCE
        ]
    if results.get("errors"):
        first = results["errors"][0].get("error") or {}
        inner = first.get("innererror") or {}
        reason = inner.get("code") or first.get("code") or "unknown"
        detail = inner.get("message") or first.get("message") or ""
        raise RuntimeError(f"{len(results['errors'])} document(s) failed in PII detection: {reason}: {detail[:200]}")
    return found


def _apply(piece: str, entities: list[dict]) -> str:
    # Replace by the detected text (longest first) so offsets and encodings don't matter
    for e in sorted(entities, key=lambda e: len(e.get("text", "")), reverse=True):
        value = e.get("text", "")
        if e.get("category") in _LANGUAGE_LABELS and len(value.strip()) >= 2:
            piece = piece.replace(value, _LANGUAGE_LABELS[e["category"]])
    return piece


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


class LanguageCheckFailed(RuntimeError):
    """Raised by mask_many(strict=True) when Azure AI Language could not check every text."""


def mask_many(texts: list[str], strict: bool = False, max_chars: int | None = None) -> list[str]:
    """Mask several texts together (fewer API calls). Rules always; Language when configured.
    strict=True raises LanguageCheckFailed instead of falling back to rules only (used by the
    storage masking job, so a file is retried on the next run instead of being half masked).
    max_chars: longest text sent to Language (default PII_LANGUAGE_MAX_CHARS); longer ones get rules only."""
    limit = LANGUAGE_MAX_CHARS if max_chars is None else max_chars
    if not PII_MASKING:
        return list(texts)
    results = [mask_rules(t) for t in texts]
    if not language_enabled():
        return results

    todo: dict[str, str] = {}                       # cache key -> rule-masked text still to check
    for i, t in enumerate(results):
        if not t.strip() or len(t) > limit:
            continue
        k = _key(t)
        with _cache_lock:
            if k in _cache:
                _cache.move_to_end(k)
                results[i] = _cache[k]
                continue
        todo[k] = t
    if not todo:
        return results

    split = {k: _pieces(t) for k, t in todo.items()}
    # Pieces that are only blank lines or spaces are kept as they are: Language rejects empty documents
    flat = [(k, j, p) for k, ps in split.items() for j, p in enumerate(ps) if p.strip()]
    batches = [flat[i:i + _DOCS_PER_REQUEST] for i in range(0, len(flat), _DOCS_PER_REQUEST)]
    masked = {k: list(ps) for k, ps in split.items()}
    failed = set()
    last_error = ""
    if len(batches) == 1:      # the usual case (one short ticket): call directly, on this thread
        futures = [(batches[0], None)]
    else:
        futures = [(b, _pool.submit(_detect, [p for _, _, p in b])) for b in batches]
    for batch, future in futures:
        try:
            found = future.result() if future else _detect([p for _, _, p in batch])
            for (k, j, p), entities in zip(batch, found):
                masked[k][j] = _apply(p, entities)
        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            log.warning("PII detection failed, using rules only: %s", last_error)
            failed.update(k for k, _, _ in batch)

    if failed and strict:
        raise LanguageCheckFailed(f"Azure AI Language could not check {len(failed)} text(s): {last_error}")
    done = {}
    for k in todo:
        if k in failed:
            done[k] = todo[k] if PII_FAIL_OPEN else "[Content hidden: personal-data check unavailable]"
            continue
        done[k] = "".join(masked[k])
        with _cache_lock:
            _cache[k] = done[k]
            _cache.move_to_end(k)
            while len(_cache) > _CACHE_SIZE:
                _cache.popitem(last=False)
    for i, t in enumerate(results):
        k = _key(t) if t.strip() and len(t) <= limit else None
        if k in done:
            results[i] = done[k]
    return results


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
