"""Tests for personal-data masking (src/app/pii.py). Run: python -m pytest tests -q"""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "app"))
import pii  # noqa: E402

SAMPLE = ("Hi, I'm Ravi Sharma. Email ravi.sharma@contoso-client.co.in, call +91 98765 43210 or 9876543210. "
          "Aadhaar 4821 7365 9012, PAN ABCDE1234F. Card 4111 1111 1111 1111.")
TECHNICAL = ("VM 10.0.0.4, rg-prod/vm-web01, event ID 4625, KB5034441, "
             "INC0012345, error 0x80070005, 2026-11-24 12:30, request 123456789012345")


def test_rules_mask_personal_data():
    out = pii.mask_rules(SAMPLE)
    for value in ["ravi.sharma@", "98765 43210", "9876543210", "4821 7365 9012", "ABCDE1234F", "4111 1111"]:
        assert value not in out
    for label in ["[EMAIL]", "[PHONE]", "[AADHAAR]", "[PAN]", "[CARD]"]:
        assert label in out


def test_rules_keep_technical_values():
    assert pii.mask_rules(TECHNICAL) == TECHNICAL


def test_stream_masker_matches_whole_text_masking():
    for size in (1, 3, 7, 50):
        masker, out = pii.StreamMasker(), ""
        for i in range(0, len(SAMPLE), size):
            out += masker.feed(SAMPLE[i:i + size])
        out += masker.flush()
        assert out == pii.mask_rules(SAMPLE), size


AZURE = ("Tenant ID: 72f988bf-86f1-41af-91ab-2d7cd011db47, subscription 3f2a1b4c-1111-2222-3333-444455556666.\n"
         "Resource: /subscriptions/3f2a1b4c-1111-2222-3333-444455556666/resourceGroups/rg-prod/providers/x\n"
         "Client ID: 0a1b2c3d-4e5f-6789-abcd-ef0123456789  Object ID: 99999999-aaaa-bbbb-cccc-dddddddddddd\n"
         "Domain contoso.onmicrosoft.com. AccountName=st1;AccountKey=" + "A" * 86 + "==;EndpointSuffix=core.windows.net\n"
         "https://st1.blob.core.windows.net/c/a.txt?sv=2022-11-02&sig=AbCdEf123%2Bxyz%3D\n"
         "Bearer eyJ0eXAiOiJKV1QiLCJhbGciOiJSUzI1NiJ9.eyJhdWQiOiJodHRwczovL21hbmFnZW1lbnQifQ.c2lnbmF0dXJlLXBhcnQ\n"
         'client_secret: "abc8Q~Xy1zAbCdEfGhIjKlMnOpQrStUvWxYz12345"  password=Sup3rS3cret!')


def test_azure_ids_and_secrets_are_hidden():
    out = pii.mask_rules(AZURE)
    for value in ["72f988bf", "3f2a1b4c", "0a1b2c3d", "99999999-aaaa", "contoso.onmicrosoft", "AAAA",
                  "AbCdEf123", "eyJ0eXAi", "8Q~Xy1z", "Sup3rS3cret"]:
        assert value not in out, value
    for label in ["[TENANT_ID-", "[SUBSCRIPTION_ID-", "[APP_ID-", "[OBJECT_ID-", "[TENANT_DOMAIN-",
                  "AccountKey=[SECRET]", "sig=[SECRET]", "[TOKEN]", "password=[SECRET]"]:
        assert label in out, label
    assert "resourceGroups/rg-prod" in out          # resource names are kept


def test_same_id_gets_same_label():
    out = pii.mask_rules(AZURE)
    labels = [part.split("]")[0] for part in out.split("[SUBSCRIPTION_ID-")[1:]]
    assert len(labels) == 2 and labels[0] == labels[1]


def test_stream_keeps_id_labels():
    for size in (1, 5, 13):
        masker, out = pii.StreamMasker(), ""
        for i in range(0, len(AZURE), size):
            out += masker.feed(AZURE[i:i + size])
        out += masker.flush()
        assert out == pii.mask_rules(AZURE), size


def test_ticket_numbers_and_ids_are_not_mistaken_for_cards():
    # 2611200040000005 passes the card checksum, but it's a ticket number, not a card
    for text in ["ticket 2611200040000005.txt", "see 2611200040000005 for details",
                 "request 482173659012 done", "file 3f2a1b4c-1111-2222-3333-444455556666.txt"]:
        assert pii.mask_rules(text) == text, text
    assert pii.mask_rules("card number 4111111111111111") == "card number [CARD]"
    assert pii.mask_rules("Aadhaar 482173659012") == "Aadhaar [AADHAAR]"


def test_decode_text_handles_windows_encodings():
    text = "Contact ravi@contoso.com, VM Fin-Dev-Wendy, error C0000034"
    for data in [text.encode("utf-16"),                      # UTF-16 with BOM (Windows "Unicode")
                 text.encode("utf-16-le"),                   # UTF-16 without BOM
                 text.encode("utf-16-be"),
                 b"\xef\xbb\xbf" + text.encode("utf-8"),     # UTF-8 with BOM
                 text.encode("utf-8"),
                 text.encode("cp1252")]:
        assert pii.decode_text(data) == text
    assert pii.decode_text("Café".encode("cp1252")) == "Café"
    assert "[EMAIL]" in pii.mask_rules(pii.decode_text(text.encode("utf-16")))
