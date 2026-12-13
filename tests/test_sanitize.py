"""Tests for src/scripts/sanitize_documents.py, with an in-memory stand-in for the storage account."""
import io
import itertools
import os
import sys

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "src", "app"))
sys.path.insert(0, os.path.join(HERE, "..", "src", "scripts"))
import pii                      # noqa: E402
import sanitize_documents as sd  # noqa: E402

_etags = itertools.count(1)


class FakeStore:
    """Behaves like BlobStore: keeps files in memory, with versions like blob versioning."""

    def __init__(self, files=None):
        self.files = {}           # name -> dict(data, etag, metadata, content_type)
        self.old_versions = {}    # name -> list of earlier data
        for name, data in (files or {}).items():
            self.write(name, data)
        self.old_versions.clear()

    def list(self):
        return {n: sd.BlobInfo(n, f["etag"], f["content_type"], dict(f["metadata"])) for n, f in self.files.items()}

    def read(self, name):
        return self.files[name]["data"]

    def write(self, name, data, metadata=None, content_type=None, overwrite=True):
        if name in self.files:
            if not overwrite:
                raise FileExistsError(name)
            self.old_versions.setdefault(name, []).append(self.files[name]["data"])
        self.files[name] = {"data": data, "etag": f"0x{next(_etags)}", "metadata": metadata or {},
                            "content_type": content_type}

    def etag(self, name):
        return self.files[name]["etag"]

    def delete(self, name):
        del self.files[name]

    def delete_old_versions(self, name):
        return len(self.old_versions.pop(name, []))


TICKET = ("Ticket INC0012345\nRaised by priya.nair@fabrikam.com, +91 98765 43210\n"
          "Subscription 3f2a1b4c-1111-2222-3333-444455556666, VM vm-web01, error 0xc0000001\n").encode()


def mask(texts):
    return [pii.mask_rules(t) for t in texts]


def test_first_run_masks_in_place_and_keeps_original():
    raw, clean = FakeStore(), FakeStore({"INC0012345.txt": TICKET})
    report = sd.run(raw, clean, mask)
    masked = clean.read("INC0012345.txt").decode()
    assert "priya.nair" not in masked and "98765" not in masked and "3f2a1b4c" not in masked
    assert "[EMAIL]" in masked and "[SUBSCRIPTION_ID-" in masked and "vm-web01" in masked and "0xc0000001" in masked
    assert raw.read("INC0012345.txt") == TICKET                    # original kept in raw
    assert clean.list()["INC0012345.txt"].metadata["masked"] == "true"
    assert report.masked_in_place == ["INC0012345.txt"] and report.old_versions_deleted == 1
    assert not clean.old_versions                                   # no unmasked version left behind


def test_second_run_changes_nothing():
    raw, clean = FakeStore(), FakeStore({"a.txt": TICKET})
    sd.run(raw, clean, mask)
    report = sd.run(raw, clean, mask)
    assert not report.changed and not report.masked_from_raw


def test_new_and_changed_originals_are_masked_from_raw():
    raw, clean = FakeStore(), FakeStore({"a.txt": TICKET})
    sd.run(raw, clean, mask)
    raw.write("b.txt", b"Contact ravi@contoso.com")
    raw.write("a.txt", TICKET + b"Update: call 9876543210\n")
    report = sd.run(raw, clean, mask)
    assert sorted(report.masked_from_raw) == ["a.txt", "b.txt"]
    assert clean.read("b.txt") == b"Contact [EMAIL]"
    assert "9876543210" not in clean.read("a.txt").decode()


def test_deleted_original_removes_masked_copy():
    raw, clean = FakeStore(), FakeStore({"a.txt": TICKET})
    sd.run(raw, clean, mask)
    raw.delete("a.txt")
    report = sd.run(raw, clean, mask)
    assert report.removed == ["a.txt"] and "a.txt" not in clean.files


def test_pdf_is_reported_not_copied_and_optionally_removed():
    raw, clean = FakeStore({"new.pdf": b"%PDF raw"}), FakeStore({"old.pdf": b"%PDF old"})
    report = sd.run(raw, clean, mask)
    assert sorted(report.unsupported) == ["new.pdf", "old.pdf"]
    assert "new.pdf" not in clean.files and clean.read("old.pdf") == b"%PDF old"
    report = sd.run(raw, clean, mask, remove_unsupported=True)
    assert report.unsupported_removed == ["old.pdf"]
    assert "old.pdf" not in clean.files and raw.read("old.pdf") == b"%PDF old"


def test_dry_run_changes_nothing():
    raw, clean = FakeStore({"b.txt": b"x@y.com"}), FakeStore({"a.txt": TICKET})
    report = sd.run(raw, clean, mask, dry_run=True)
    assert report.masked_in_place == ["a.txt"] and report.masked_from_raw == ["b.txt"]
    assert clean.read("a.txt") == TICKET and "b.txt" not in clean.files and "a.txt" not in raw.files


def test_word_file_is_masked():
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Raised by priya.nair@fabrikam.com")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Tenant ID 72f988bf-86f1-41af-91ab-2d7cd011db47"
    buffer = io.BytesIO()
    document.save(buffer)
    out = docx.Document(io.BytesIO(sd.mask_word_file(buffer.getvalue(), mask)[0]))
    text = "\n".join(p.text for p in out.paragraphs) + "\n" + out.tables[0].cell(0, 0).text
    assert "priya.nair" not in text and "72f988bf" not in text
    assert "[EMAIL]" in text and "[TENANT_ID-" in text


def test_failed_language_check_leaves_file_for_next_run():
    raw, clean = FakeStore(), FakeStore({"a.txt": TICKET, "b.txt": b"Contact ravi@contoso.com"})

    def flaky(texts):
        if any("priya" in t for t in texts):
            raise pii.LanguageCheckFailed("throttled")
        return mask(texts)

    report = sd.run(raw, clean, flaky)
    assert report.failed == ["a.txt"] and report.masked_in_place == ["b.txt"]
    assert clean.read("a.txt") == TICKET and "masked" not in clean.list()["a.txt"].metadata   # untouched
    report = sd.run(raw, clean, mask)                       # next run retries it
    assert report.masked_in_place == ["a.txt"] and "priya" not in clean.read("a.txt").decode()


def test_strict_mode_raises_when_language_fails():
    from unittest import mock
    with mock.patch.object(pii, "LANGUAGE_ENDPOINT", "https://example"), \
         mock.patch.object(pii, "_credential", object()), \
         mock.patch.object(pii, "_detect", side_effect=RuntimeError("429")):
        pii._cache.clear()
        with pytest.raises(pii.LanguageCheckFailed):
            pii.mask_many(["Ravi Sharma"], strict=True)
        assert pii.mask_many(["Ravi Sharma, ravi@contoso.com"]) == ["Ravi Sharma, [EMAIL]"]   # chat: rules only


def test_many_files_in_parallel():
    files = {f"t{i:04}.txt": f"Ticket {i} from user{i}@contoso.com".encode() for i in range(300)}
    raw, clean = FakeStore(), FakeStore(files)
    report = sd.run(raw, clean, mask, workers=8)
    assert len(report.masked_in_place) == 300 and not report.failed
    assert report.masked_in_place == sorted(files)                    # report stays in a stable order
    assert all(b"@contoso.com" not in clean.read(n) for n in files)
    assert all(raw.read(n) == files[n] for n in files)
    assert not sd.run(raw, clean, mask, workers=8).changed


def test_utf16_ticket_is_masked_and_saved_as_utf8():
    original = "Raised by priya.nair@fabrikam.com\r\nVM Fin-Dev-Wendy failing with C0000034\r\n".encode("utf-16")
    raw, clean = FakeStore(), FakeStore({"2311280040009981.txt": original})
    report = sd.run(raw, clean, mask)
    out = clean.read("2311280040009981.txt")
    assert report.masked_in_place == ["2311280040009981.txt"]
    assert b"\x00" not in out and out.decode("utf-8").startswith("Raised by [EMAIL]")
    assert "Fin-Dev-Wendy" in out.decode("utf-8")
    assert clean.files["2311280040009981.txt"]["content_type"] == "text/plain; charset=utf-8"
    assert raw.read("2311280040009981.txt") == original              # original kept as it was


def test_files_masked_by_older_version_are_redone_from_original():
    original = "Contact ravi@contoso.com".encode("utf-16")
    raw, clean = FakeStore({"a.txt": original}), FakeStore()
    sd.run(raw, clean, mask)
    clean.files["a.txt"]["metadata"]["mask_version"] = "1"          # as left by the first version
    clean.files["a.txt"]["data"] = b"\xef\xbf\xbd\xef\xbf\xbdC\x00o\x00"   # what version 1 wrote for UTF-16
    report = sd.run(raw, clean, mask)
    assert report.masked_from_raw == ["a.txt"]
    assert clean.read("a.txt") == b"Contact [EMAIL]"



def test_long_ticket_gets_rules_first_then_full_name_check():
    from unittest import mock
    long_ticket = ("Raised by Priya Nair, priya.nair@fabrikam.com\n" + "log line\n" * 20).encode()
    short_ticket = b"Raised by Ravi Sharma"
    calls = []

    def language(texts, limit):
        out = []
        for t in texts:
            masked = pii.mask_rules(t)
            if len(t) <= limit:                      # what Azure AI Language would add: names
                calls.append(len(t))
                masked = masked.replace("Priya Nair", "[PERSON]").replace("Ravi Sharma", "[PERSON]")
            out.append(masked)
        return out

    def strict(texts):
        return language(texts, 50)
    strict.max_chars = 50

    def full(texts):
        return language(texts, 10**12)
    full.max_chars = 10**12

    raw, clean = FakeStore({"long.txt": long_ticket, "short.txt": short_ticket}), FakeStore()
    with mock.patch.object(pii, "language_enabled", return_value=True):
        report = sd.run(raw, clean, strict, mask_many_full=full, upgrade_limit=0)
        assert clean.list()["long.txt"].metadata["name_check"] == "rules-only"
        assert clean.list()["short.txt"].metadata["name_check"] == "full"
        assert b"Priya Nair" in clean.read("long.txt") and b"[EMAIL]" in clean.read("long.txt")  # rules only so far
        assert report.rules_only_left == 1

        report = sd.run(raw, clean, strict, mask_many_full=full, upgrade_limit=100)    # the nightly catch-up
        assert report.names_upgraded == ["long.txt"] and report.rules_only_left == 0
        assert b"Priya Nair" not in clean.read("long.txt") and b"[PERSON]" in clean.read("long.txt")
        assert clean.list()["long.txt"].metadata["name_check"] == "full"
        assert not sd.run(raw, clean, strict, mask_many_full=full, upgrade_limit=100).changed
