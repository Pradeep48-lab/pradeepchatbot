"""Mask personal data, Azure IDs and secrets in the files the chatbot reads.

Two containers:
  documents-raw  originals; only a few admins and this job can read it
  documents      masked copies; the search indexer and the chatbot read only this

What one run does (safe to run again and again):
  1. Files already in `documents` that are not masked yet (the first run, or a file uploaded
     there by mistake): the original is copied to `documents-raw`, then replaced by a masked copy.
  2. Files in `documents-raw` that are new or changed since the last run: a masked copy is
     written to `documents`.
  3. Files deleted from `documents-raw`: their masked copy is removed from `documents`.
  4. After a masked copy is written, older versions of that file in `documents` are deleted,
     because blob versioning would otherwise keep the unmasked text.
  5. Optionally starts the search indexer so the index is rebuilt from the masked files.

Text files and Word (.docx) files are masked. PDFs and other files can't be edited safely; they
are listed in the report. New ones in `documents-raw` are not copied to `documents`; ones already
in `documents` are left there unless --remove-unsupported is given (the original is kept in raw).

Masking uses src/app/pii.py, the same rules and Azure AI Language check the app uses.
PII_LABEL_KEY must be the same value as the App Service setting, so an ID gets the same label
(for example [SUBSCRIPTION_ID-7c1e]) in the files and in the chat.

Run:
  python src/scripts/sanitize_documents.py --dry-run          # report only, change nothing
  python src/scripts/sanitize_documents.py --run-indexer      # mask, then re-index
  python src/scripts/sanitize_documents.py --workers 10       # more files at the same time

Settings (environment variables):
  AZURE_STORAGE_ACCOUNT_URL   https://<account>.blob.core.windows.net (required)
  CLEAN_CONTAINER             default "documents"
  RAW_CONTAINER               default "documents-raw"
  PII_LABEL_KEY               required (same as the App Service setting)
  AZURE_LANGUAGE_ENDPOINT     optional; adds names and addresses
  AZURE_SEARCH_ENDPOINT       needed for --run-indexer
  INDEXER_NAME                default "document-indexer"
"""
import argparse
import io
import mimetypes
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

log = logging.getLogger("sanitize")

TEXT_EXTENSIONS = {".txt", ".md", ".log", ".csv", ".json", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".html", ".htm"}
WORD_EXTENSIONS = {".docx"}
# Stored on each masked file; raising it makes the next run mask every file again from its original.
# 2: UTF-16 tickets are now read correctly and saved as UTF-8 (version 1 couldn't mask them).
MASK_VERSION = "2"


def file_kind(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    if ext in TEXT_EXTENSIONS:
        return "text"
    if ext in WORD_EXTENSIONS:
        return "word"
    return "unsupported"


# ---------------------------------------------------------------------------
# Masking file contents
# ---------------------------------------------------------------------------
def mask_text_file(data: bytes, mask_many) -> tuple[bytes, str]:
    """Read the file in whatever encoding it uses, mask it, and save it as UTF-8.
    Also returns whether Azure AI Language checked it for names ("full") or the file was too long and
    got the rules only ("rules-only", picked up later by --upgrade-rules-only)."""
    import pii
    text = pii.decode_text(data)
    check = "full" if pii.language_enabled() and len(text) <= getattr(mask_many, "max_chars", pii.LANGUAGE_MAX_CHARS) \
        else ("rules-only" if pii.language_enabled() else "full")
    return mask_many([text])[0].encode("utf-8"), check


def content_type_for(name: str, original: str | None) -> str | None:
    """Masked text files are always saved as UTF-8, so say so (an original may have said UTF-16)."""
    if file_kind(name) == "text":
        return (mimetypes.guess_type(name)[0] or "text/plain") + "; charset=utf-8"
    return original


def mask_word_file(data: bytes, mask_many) -> tuple[bytes, str]:
    """Mask every paragraph in the body, tables, headers and footers of a .docx file.
    A changed paragraph keeps the formatting of its first run."""
    from docx import Document   # python-docx

    document = Document(io.BytesIO(data))
    paragraphs = []

    def collect(container):
        paragraphs.extend(container.paragraphs)
        for table in getattr(container, "tables", []):
            for row in table.rows:
                for cell in row.cells:
                    collect(cell)

    collect(document)
    for section in document.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer):
            collect(part)

    texts = [p.text for p in paragraphs]
    for paragraph, before, after in zip(paragraphs, texts, mask_many(texts)):
        if after != before and paragraph.runs:
            paragraph.runs[0].text = after
            for run in paragraph.runs[1:]:
                run.text = ""
    out = io.BytesIO()
    document.save(out)
    return out.getvalue(), "full"      # paragraphs are short, so Language always checks them


def mask_file(name: str, data: bytes, mask_many) -> tuple[bytes, str] | None:
    kind = file_kind(name)
    if kind == "text":
        return mask_text_file(data, mask_many)
    if kind == "word":
        return mask_word_file(data, mask_many)
    return None


# ---------------------------------------------------------------------------
# Storage access (a small wrapper, so the logic can be tested without Azure)
# ---------------------------------------------------------------------------
@dataclass
class BlobInfo:
    name: str
    etag: str
    content_type: str | None = None
    metadata: dict = field(default_factory=dict)


class BlobStore:
    def __init__(self, container_client):
        self.container = container_client

    def list(self) -> dict[str, BlobInfo]:
        return {
            b.name: BlobInfo(b.name, (b.etag or "").strip('"'),
                             getattr(b.content_settings, "content_type", None), dict(b.metadata or {}))
            for b in self.container.list_blobs(include=["metadata"])
        }

    def read(self, name: str) -> bytes:
        return self.container.get_blob_client(name).download_blob().readall()

    def write(self, name: str, data: bytes, metadata: dict | None = None,
              content_type: str | None = None, overwrite: bool = True) -> None:
        from azure.storage.blob import ContentSettings
        settings = ContentSettings(content_type=content_type) if content_type else None
        self.container.upload_blob(name, data, overwrite=overwrite, metadata=metadata or {}, content_settings=settings)

    def etag(self, name: str) -> str:
        return (self.container.get_blob_client(name).get_blob_properties().etag or "").strip('"')

    def delete(self, name: str) -> None:
        self.container.delete_blob(name, delete_snapshots="include")

    def delete_old_versions(self, name: str) -> int:
        """Delete every version of `name` except the current one (versioning keeps the unmasked text)."""
        removed = 0
        for b in self.container.list_blobs(name_starts_with=name, include=["versions"]):
            if b.name == name and b.version_id and not getattr(b, "is_current_version", False):
                self.container.delete_blob(name, version_id=b.version_id)
                removed += 1
        return removed


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------
@dataclass
class Report:
    masked_in_place: list[str] = field(default_factory=list)
    masked_from_raw: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    unsupported_removed: list[str] = field(default_factory=list)
    old_versions_deleted: int = 0
    names_upgraded: list[str] = field(default_factory=list)
    rules_only_left: int = 0
    failed: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.masked_in_place or self.masked_from_raw or self.removed or self.unsupported_removed
                    or self.names_upgraded)


def _masked_metadata(source_etag: str, name_check: str = "full") -> dict:
    return {"masked": "true", "mask_version": MASK_VERSION, "source_etag": source_etag, "name_check": name_check,
            "masked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def _is_current(info: BlobInfo | None, raw_etag: str) -> bool:
    return bool(info) and info.metadata.get("masked") == "true" \
        and info.metadata.get("mask_version") == MASK_VERSION and info.metadata.get("source_etag") == raw_etag


SLOW_FILE_SECONDS = 60


def _language_stats() -> str:
    try:
        import pii
        return (f"; Language requests {pii.stats['language_requests']}, throttled {pii.stats['throttled']}, "
                f"timeouts {pii.stats['timeouts']}")
    except Exception:
        return ""


def _parallel(items, work, workers: int, label: str, report: Report):
    """Run work(item) for every item on `workers` threads; returns {item: result}, logging progress
    every 100 files with the speed, Language requests and throttling, and naming any slow file."""
    results, done = {}, 0
    if not items:
        return results
    started = time.monotonic()

    def timed(item):
        t0 = time.monotonic()
        result = work(item)
        seconds = time.monotonic() - t0
        if seconds > SLOW_FILE_SECONDS:
            log.info("Slow file: %s took %.0f s", item, seconds)
        return result

    with ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="mask") as pool:
        futures = {pool.submit(timed, item): item for item in items}
        for future in as_completed(futures):
            results[futures[future]] = future.result()
            done += 1
            if done % 100 == 0 or done == len(items):
                failed = sum(1 for r in results.values() if r[0] == "failed")
                minutes = (time.monotonic() - started) / 60
                rate = done / minutes if minutes > 0 else 0
                left = (len(items) - done) / rate if rate else 0
                if minutes < 0.1:
                    # Finished almost at once (a dry run, or nothing to do): a speed would be meaningless.
                    log.info("... %s: %d of %d done (%d failed so far)%s",
                             label, done, len(items), failed, _language_stats())
                else:
                    log.info("... %s: %d of %d done (%d failed so far) - %.0f files/min, about %.0f min left%s",
                             label, done, len(items), failed, rate, left, _language_stats())
    return results


def run(raw: BlobStore, clean: BlobStore, mask_many, dry_run: bool = False,
        delete_removed: bool = True, remove_unsupported: bool = False, workers: int = 6,
        upgrade_limit: int = 0, mask_many_full=None) -> Report:
    """One masking run. Files are processed `workers` at a time; each file is independent, and a file
    whose masking fails is left exactly as it was and retried on the next run."""
    report = Report()
    clean_files = clean.list()
    raw_files = raw.list()

    # 1. Unmasked files already in `documents`: keep the original in raw, mask in place
    todo = sorted(n for n, i in clean_files.items() if i.metadata.get("masked") != "true")
    if todo:
        log.info("%d file(s) in the chatbot's container are not masked yet", len(todo))
    for name in [n for n in todo if file_kind(n) == "unsupported"]:      # PDFs etc.: quick, done here
        report.unsupported.append(name)
        if remove_unsupported:
            if not dry_run:
                if name not in raw_files:
                    raw.write(name, clean.read(name), content_type=clean_files[name].content_type, overwrite=False)
                clean.delete(name)
            report.unsupported_removed.append(name)

    def mask_in_place(name):
        info = clean_files[name]
        try:
            if dry_run:
                return ("masked", 0)
            data = clean.read(name)
            masked, check = mask_file(name, data, mask_many)     # first, so a failure leaves everything as it was
            if name in raw_files:
                log.info("Kept the existing original of %s in the raw container", name)
                raw_etag = raw_files[name].etag
            else:
                raw.write(name, data, content_type=info.content_type, overwrite=False)
                raw_etag = raw.etag(name)
            clean.write(name, masked, _masked_metadata(raw_etag, check), content_type_for(name, info.content_type))
            return ("masked", clean.delete_old_versions(name))
        except Exception as e:
            log.error("Masking %s failed: %s: %s", name, type(e).__name__, e)
            return ("failed", 0)

    in_place = [n for n in todo if file_kind(n) != "unsupported"]
    for name, (outcome, versions) in sorted(_parallel(in_place, mask_in_place, workers, "in place", report).items()):
        (report.masked_in_place if outcome == "masked" else report.failed).append(name)
        report.old_versions_deleted += versions

    # 2. New or changed originals in raw: write a masked copy to `documents`
    raw_files = raw.list()
    clean_files = clean.list()
    from_raw = []
    for name, info in sorted(raw_files.items()):
        if _is_current(clean_files.get(name), info.etag) or name in report.masked_in_place or name in report.failed:
            continue
        if file_kind(name) == "unsupported":
            if name not in clean_files and name not in report.unsupported:
                report.unsupported.append(name)
            continue
        from_raw.append(name)

    def mask_from_raw(name):
        info = raw_files[name]
        try:
            if dry_run:
                return ("masked", 0)
            masked, check = mask_file(name, raw.read(name), mask_many)
            clean.write(name, masked, _masked_metadata(info.etag, check), content_type_for(name, info.content_type))
            return ("masked", clean.delete_old_versions(name))
        except Exception as e:
            log.error("Masking %s failed: %s: %s", name, type(e).__name__, e)
            return ("failed", 0)

    for name, (outcome, versions) in sorted(_parallel(from_raw, mask_from_raw, workers, "from raw", report).items()):
        (report.masked_from_raw if outcome == "masked" else report.failed).append(name)
        report.old_versions_deleted += versions

    # 2b. Long tickets that got the rules only: run the full name check on up to `upgrade_limit` of them
    clean_files = clean.list()
    pending = sorted(n for n, i in clean_files.items()
                     if i.metadata.get("name_check") == "rules-only" and n in raw_files and n not in report.failed)
    chosen = pending[:upgrade_limit] if upgrade_limit and mask_many_full else []

    def upgrade(name):
        info = raw_files[name]
        try:
            if dry_run:
                return ("masked", 0)
            masked, _ = mask_file(name, raw.read(name), mask_many_full)
            clean.write(name, masked, _masked_metadata(info.etag, "full"), content_type_for(name, info.content_type))
            return ("masked", clean.delete_old_versions(name))
        except Exception as e:
            log.error("Name check for %s failed: %s: %s", name, type(e).__name__, e)
            return ("failed", 0)

    for name, (outcome, versions) in sorted(_parallel(chosen, upgrade, workers, "name check", report).items()):
        (report.names_upgraded if outcome == "masked" else report.failed).append(name)
        report.old_versions_deleted += versions
    report.rules_only_left = len(pending) - len(report.names_upgraded)

    # 3. Originals deleted from raw: remove their masked copy
    if delete_removed:
        for name, info in sorted(clean_files.items()):
            if info.metadata.get("masked") == "true" and name not in raw_files:
                if not dry_run:
                    clean.delete(name)
                report.removed.append(name)
    return report


def print_report(report: Report, dry_run: bool) -> None:
    verb = "Would" if dry_run else "Did"
    lines = [
        f"{verb} mask in place (original copied to raw): {len(report.masked_in_place)}",
        f"{verb} mask new or changed files from raw:     {len(report.masked_from_raw)}",
        f"{verb} remove copies whose original was deleted: {len(report.removed)}",
        f"Old versions deleted:                          {report.old_versions_deleted}",
        f"{verb} run the full name check on long tickets: {len(report.names_upgraded)}"
        f" ({report.rules_only_left} long tickets still have rules-only masking)",
        f"PDF or other files that can't be masked:      {len(report.unsupported)}"
        + (f" ({len(report.unsupported_removed)} removed from the chatbot's container)" if report.unsupported_removed else ""),
        f"Failed:                                        {len(report.failed)}",
    ]
    print("\n".join(lines))
    for title, names in (("Can't be masked (convert to text or remove):", report.unsupported),
                         ("Failed:", report.failed)):
        if names:
            print(title)
            for n in names:
                print("  -", n)


def make_credential():
    """Azure sign-in that keeps working in runs longer than an hour.

    In GitHub Actions, the Azure CLI login from azure/login holds a GitHub token that expires after a
    few minutes. When the first Azure token runs out (about an hour later), the CLI can't renew it and
    the run fails with AADSTS700024. Here we ask GitHub for a fresh token each time Azure needs one.
    Outside GitHub (an engineer's laptop), the usual DefaultAzureCredential is used.
    """
    from azure.identity import ClientAssertionCredential, DefaultAzureCredential
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    client_id = os.environ.get("AZURE_CLIENT_ID")
    tenant_id = os.environ.get("AZURE_TENANT_ID")
    if not (url and request_token and client_id and tenant_id):
        return DefaultAzureCredential()

    import httpx

    def github_token() -> str:
        # Append to GitHub's URL: it already has its own query string, which params= would replace.
        separator = "&" if "?" in url else "?"
        response = httpx.get(f"{url}{separator}audience=api://AzureADTokenExchange",
                             headers={"Authorization": f"bearer {request_token}"}, timeout=30)
        response.raise_for_status()
        return response.json()["value"]

    print("Azure sign-in: GitHub OIDC, renewed as needed")
    return ClientAssertionCredential(tenant_id=tenant_id, client_id=client_id, func=github_token)


def run_indexer(search_endpoint: str, indexer_name: str, credential) -> None:
    from azure.core.exceptions import HttpResponseError
    from azure.search.documents.indexes import SearchIndexerClient
    client = SearchIndexerClient(endpoint=search_endpoint, credential=credential)
    # Starting the indexer is a convenience: the files are already masked, and the midnight run picks
    # them up anyway. So a problem here is reported as a warning and never fails the masking job.
    try:
        client.run_indexer(indexer_name)
        print(f"Started indexer {indexer_name}")
    except HttpResponseError as e:
        text = str(e).lower()
        if e.status_code == 409 or "in progress" in text or "already" in text:
            print(f"Indexer {indexer_name} is already running; it will pick up the masked files")
        else:
            print(f"::warning::Could not start indexer {indexer_name} (HTTP {e.status_code}): {e.message}. "
                  "The files are masked; the midnight indexer run will pick them up.")
    except Exception as e:  # sign-in or network problem
        print(f"::warning::Could not start indexer {indexer_name}: {e}. "
              "The files are masked; the midnight indexer run will pick them up.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="report what would change, change nothing")
    parser.add_argument("--run-indexer", action="store_true", help="start the search indexer when files changed")
    parser.add_argument("--no-delete", action="store_true", help="keep masked copies whose original was deleted")
    parser.add_argument("--workers", type=int, default=6,
                        help="files processed at the same time (default 6; lower it if Language keeps throttling)")
    parser.add_argument("--upgrade-rules-only", type=int, default=0, metavar="N",
                        help="run the full Azure AI Language name check on up to N long tickets that got the rules only")
    parser.add_argument("--remove-unsupported", action="store_true",
                        help="move PDFs and other files that can't be masked out of the chatbot's container")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # The Azure SDK and httpx log every HTTP request at INFO; with thousands of files that floods the
    # GitHub log (it gets truncated) and slows the run. Keep only their warnings and errors.
    for noisy in ("azure", "httpx", "httpcore", "urllib3", "msal"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if not os.environ.get("PII_LABEL_KEY"):
        print("PII_LABEL_KEY is not set. Use the same value as the App Service setting, "
              "so IDs get the same labels in files and in chat.", file=sys.stderr)
        return 2

    from azure.storage.blob import BlobServiceClient
    import pii

    credential = make_credential()
    pii.configure(credential)
    service = BlobServiceClient(os.environ["AZURE_STORAGE_ACCOUNT_URL"], credential=credential)
    clean = BlobStore(service.get_container_client(os.environ.get("CLEAN_CONTAINER", "documents")))
    raw = BlobStore(service.get_container_client(os.environ.get("RAW_CONTAINER", "documents-raw")))
    print("Azure AI Language (names, addresses):", "on" if pii.language_enabled() else "off (rules only)")

    # strict: if Azure AI Language can't check a file, leave the file untouched and retry it next run
    def mask_strict(texts):
        return pii.mask_many(texts, strict=True)
    mask_strict.max_chars = pii.LANGUAGE_MAX_CHARS

    def mask_full(texts):           # no length limit: used to catch up on long tickets
        return pii.mask_many(texts, strict=True, max_chars=10**12)
    mask_full.max_chars = 10**12

    report = run(raw, clean, mask_strict, dry_run=args.dry_run,
                 delete_removed=not args.no_delete, remove_unsupported=args.remove_unsupported,
                 workers=args.workers, upgrade_limit=args.upgrade_rules_only,
                 mask_many_full=mask_full if pii.language_enabled() else None)
    print_report(report, args.dry_run)

    if args.run_indexer and report.changed and not args.dry_run:
        try:  # belt and braces: nothing after the masking may fail the job
            run_indexer(os.environ["AZURE_SEARCH_ENDPOINT"], os.environ.get("INDEXER_NAME", "document-indexer"), credential)
        except Exception as e:
            print(f"::warning::Could not start the indexer: {e}. The files are masked; the midnight run will pick them up.")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
