# Latest change: storage masking removed

At the owner's request, files in storage and the search index are no longer masked. Everything below about the masking job, `documents-raw` and the nightly name check is history.

Removed:
- `src/scripts/sanitize_documents.py`, `.github/workflows/sanitize.yml` and `tests/test_sanitize.py`
- The `documents-raw` container from Bicep (`storage.bicep`, `main.bicep`), and the GitHub roles only the masking job used: Storage Blob Data Contributor on `documents-raw`, Storage Blob Data Owner on `documents`, Cognitive Services User on Language (`roles.bicep`).

Still in place: the app masks client data **at question time**, before the AI, Prompt Shields and the chat history see it (`pii.py`, `main.py`), with the same rules, Azure AI Language for names, and `PII_LABEL_KEY` labels. New tickets are uploaded straight to `documents`.

A Bicep redeploy does **not** delete the existing `documents-raw` container or the old role assignments (deployments only add and update). Remove them by hand once the original tickets are back in `documents`.

---

# Changes in this update: data protection

This update stops client data, Azure IDs and secrets from reaching the AI model, masks the files
in the storage account itself, removes the unused customer-reply feature, and fixes knowledge-gap
logging. Push it to the **dev** branch first.

## Summary

| Area | What changed | Why |
|---|---|---|
| Knowledge gaps | Any answer that cites none of our files is logged as a gap and labelled as general knowledge | The model sometimes skipped the "not found" marker (Cisco ASA test), so gaps were missed |
| Draft reply | `/draft-reply` endpoint, its prompt and its setting removed | Not used, and it could put one client's details into an email to another client |
| Personal data | Emails, phone numbers, names, addresses, card, Aadhaar and PAN numbers are masked before the model | Tickets contain client data; the model and chat history don't need it |
| Azure IDs | Tenant, subscription, app and object IDs and `*.onmicrosoft.com` domains are masked | The model should not know our tenant or subscriptions |
| Secrets | Account keys, connection strings, SAS signatures, client secrets, passwords, tokens and private keys are masked | A pasted secret must never reach the model or be saved |
| Downloads | Text files download masked; PDF, Word and other binary downloads are off | Download was a way round the masking |
| Chat history | Deleted automatically after 90 days | Less stored data means less risk |
| Logs | Knowledge-gap log lines no longer contain the question text | Logs should hold IDs, not content |
| Search access | AI Search can read only the `documents` container, not the whole storage account | Least privilege |
| Files in storage | Originals move to a restricted `documents-raw` container; `documents` (what the chatbot and index read) holds masked copies, refreshed nightly | Client data no longer sits raw in the chatbot's container or the search index |
| Tests | 27 automated tests; the app pipeline runs them before every deployment | A failing test now stops a bad deployment |

## Masking job: no nightly schedule (run by hand)

The masking workflow no longer runs every night; start it from **Actions → Mask client data in documents → Run workflow** after uploading tickets to `documents-raw`. The long-ticket name check now defaults to **0** per run, so a run only masks new or changed tickets unless you ask for more. Reason: Azure AI Language cost.

What this means: a ticket uploaded to `documents-raw` stays invisible to the chatbot until someone runs the workflow (it then starts the indexer, so the ticket is searchable in about half an hour).

## Masking job: failed at the very end when starting the indexer

The run on 13 Dec masked everything (Failed: 0), then crashed with a traceback while starting the search indexer. Starting the indexer is now best-effort: "already running" is recognised (HTTP 409, "in progress"), and any other problem shows as a yellow warning in GitHub instead of failing the job. The midnight indexer picks the files up either way.

## Masking job: sign-in expired after an hour (AADSTS700024)

Long runs failed with *"Client assertion is not within its valid time range"*: the Azure CLI login from `azure/login` can't renew its token after about an hour. The job now asks GitHub for a fresh sign-in token whenever Azure needs one (`make_credential()` in `src/scripts/sanitize_documents.py`; `AZURE_CLIENT_ID` and `AZURE_TENANT_ID` passed in `sanitize.yml`). On a laptop it still uses your normal Azure login.

## Search indexer was timing out every night

Every nightly run hit Azure's 2-hour limit for indexers with a skillset and got through only about 100 tickets, because the embedding limit (50K tokens a minute) was too low for the largest tickets.

- Indexer stays **nightly at 12:00 AM IST**. A timed-out run carries on the next night. To clear a backlog faster, press **Run** on the indexer in the portal.
- One unreadable file no longer stops the whole run (up to 10 allowed, each still listed as an error).
- Embedding deployment raised from 50K to **325K tokens per minute** (2.02M quota free in East US) (`infra/modules/openai.bicep`, parameter `embeddingCapacity`). Billing is per token, so this costs nothing extra; it must fit your quota.

## Attachments and pasted pictures turned off

Screenshots and files go to the AI exactly as uploaded and **cannot be masked**, so they are now **off by default**:

- The paperclip button is hidden; pasting or dragging a picture or file shows *"…turned off because they can contain client data. Paste the error message as text instead."*
- The server refuses any attachment with HTTP 400, even if someone calls the API directly.
- New endpoint `GET /config` tells the page whether attachments are allowed.
- To turn them back on **in dev only**: Bicep parameter `allowAttachments=true` (sets the App Service setting `ALLOW_ATTACHMENTS`). Keep it `false` in production.
- Files changed: `src/app/main.py`, `src/app/static/app.js`, `src/app/static/index.html`, `infra/main.bicep`, `infra/modules/appservice.bicep`.

## Fix: UTF-16 tickets (mask version 2)

Some tickets are saved in **UTF-16** (Windows "Unicode" text). They were read as UTF-8, so the viewer showed a blank between every letter, the model saw garbled text, and **the masking rules could not find emails or IDs in them**. Version 1 of the masking job also saved them back with a broken encoding.

- New `decode_text()` in `pii.py` reads UTF-8, UTF-16 (with or without a BOM) and older Windows text. Used by the viewer, full-ticket reading, the data questions (`inventory.py`) and the masking job.
- Masked text files are now always saved as **UTF-8** (`text/plain; charset=utf-8`).
- `MASK_VERSION` is now `"2"`: the next masking run **re-masks every file from its original** in `documents-raw`, which repairs the files version 1 got wrong.
- **Long tickets** (over 100,000 characters) get rules-only masking first (emails, phones, IDs, secrets), so a bulk run finishes quickly. They are marked `name_check=rules-only`, and every run then gives up to 100 of them the full Azure AI Language name check (`--upgrade-rules-only`, the **Long tickets** input on manual runs), so the backlog clears over a few nights.
- Language requests that time out are retried (60 s per reply), and progress lines show requests, throttling and timeouts.



### New files
| File | What it is |
|---|---|
| `src/app/pii.py` | The masking module. Rules for secrets, Azure IDs and personal data (always on, free), plus Azure AI Language for names and addresses. Same ID always gets the same label suffix, e.g. `[SUBSCRIPTION_ID-7c1e]`, so the model can tell IDs apart without knowing them. Results are cached. |
| `infra/modules/language.bicep` | Azure AI Language resource (keys disabled, managed identity only) used to detect names and addresses |
| `src/scripts/sanitize_documents.py` | Masks the files at rest: copies originals to `documents-raw`, writes masked text and Word files to `documents`, removes copies of deleted originals, deletes old blob versions, lists PDFs, starts the indexer. Safe to run repeatedly; `--dry-run` changes nothing. |
| `.github/workflows/sanitize.yml` | Runs the script every night at 11:30 PM IST (before the 12:00 AM indexer), or by hand with Dry run / Remove unsupported options |
| `tests/test_sanitize.py` | 10 tests (including: 300 files masked in parallel; a file whose Azure AI Language check fails is left untouched and retried next run): first run masks in place and keeps the original; second run changes nothing; new, changed and deleted originals; PDFs reported and optionally removed; dry run; Word files |
| `tests/test_pii.py` | 9 tests (including: 16-digit ticket numbers and 12-digit IDs are not mistaken for card or Aadhaar numbers): personal data, Azure IDs and secrets are hidden; technical values (IPs, event IDs, KB numbers, error codes, resource names) are kept; streaming masks the same way; Language failures fall back to the rules |
| `CHANGES.md` | This file |

### Changed files
| File | Changes |
|---|---|
| `src/app/main.py` | Masks the question, pasted text, retrieved sections, whole tickets and data-question answers before the model. Masks the answer while it streams and before it is saved. Logs answers with no cited sources as knowledge gaps. Viewer and text downloads are masked; binary downloads are off (`ALLOW_ORIGINAL_DOWNLOAD`). Knowledge-gap log lines no longer include the question. Prompt tells the model to keep labels like `[SUBSCRIPTION_ID-xxxx]` and never ask for real values. `/draft-reply` removed. |
| `src/app/assistant.py` | Customer-reply prompt and function removed |
| `src/app/static/app.js` | The source viewer still highlights the sections used when both the file and the sections are masked |
| `infra/main.bicep` | New parameters: `enablePiiDetection` (default `true`), `languageName`, `historyRetentionDays` (default `90`). Deploys the Language resource. |
| `infra/modules/appservice.bicep` | New app setting `AZURE_LANGUAGE_ENDPOINT` |
| `infra/modules/storage.bicep` | New `documents-raw` container for originals |
| `infra/modules/roles.bicep` | App gets Cognitive Services User on the Language resource. Search's storage role is now scoped to the `documents` container. The GitHub identity gets Blob Data Contributor on `documents-raw`, Blob Data Owner on `documents` (needed to delete old versions) and Cognitive Services User on Language, for the masking job. The app gets **no** access to `documents-raw`. |
| `infra/modules/cosmos.bicep` | Chat history container has a 90-day time to live |
| `.github/workflows/deploy_app.yml` | Runs the tests before deploying; sets `PII_LABEL_KEY` on the App Service from the GitHub secret |
| `README.md` | New "Personal data (PII) masking" section; draft-reply row removed |

## New settings (App Service, all optional)

| Setting | Default | What it does |
|---|---|---|
| `PII_MASKING` | `true` | Turns all masking on or off |
| `PII_MASK_AZURE_IDS` | `true` | Masks tenant, subscription, app and object IDs |
| `PII_LABEL_KEY` | random at start-up | Set automatically from the GitHub secret `PII_LABEL_KEY` by `deploy_app.yml`. Must be the same for the app and the masking job. |
| `PII_MASK_IP_ADDRESSES` | `false` | IPs are kept because engineers need them to troubleshoot |
| `PII_MIN_CONFIDENCE` | `0.8` | How sure Azure AI Language must be before masking a name or address |
| `PII_FAIL_OPEN` | `true` | If Language is unreachable: `true` = rules only, `false` = hide the text |
| `PII_MASK_SOURCE_VIEWER` | `true` | Viewer and text downloads show masked text |
| `ALLOW_ORIGINAL_DOWNLOAD` | `false` | Allows downloading original PDF, Word and other binary files |

## How to deploy

1. **Create a GitHub secret** `PII_LABEL_KEY` (repo → Settings → Secrets and variables → Actions) with a long random value, for example the output of `openssl rand -hex 32`. Never change it afterwards, or labels change.
2. Copy the files into your repo on the **dev** branch, then commit and push:
   ```bash
   git checkout dev
   git add -A
   git commit -m "Data protection: mask PII, Azure IDs and secrets in chat and storage; remove draft reply; fix gap logging"
   git push
   ```
3. Run the **infrastructure** workflow (`deploy.yml`). It creates the Language resource, the `documents-raw` container, the roles, the 90-day expiry and the narrower Search role.
4. Run the **app** workflow (`deploy_app.yml`). Tests run first; it then sets `PII_LABEL_KEY` on the App Service and deploys.
5. Run **Mask client data in documents** (`sanitize.yml`) by hand with **Dry run** ticked. Check the list of files and PDFs in the log.
6. Run it again with **Dry run** unticked. Originals are copied to `documents-raw`, `documents` is masked, and the indexer starts.
7. From now on, **upload new tickets to `documents-raw`**, not `documents`. The nightly run publishes masked copies.

## Things to know

- **Chats older than 90 days are deleted** shortly after step 3. Export anything you need first.
- **Searching by a client's email, name or a subscription ID no longer works**, because the question is masked before the search.
- **Answers may take 0.5–1 s longer** the first time a ticket is checked by Azure AI Language; repeats come from the cache.
- **The old Search role at storage-account level is not removed by Bicep.** After step 3, delete it: Storage account → Access control (IAM) → Role assignments → the Search service's "Storage Blob Data Reader" at *This resource* scope (keep the one on the `documents` container).
- **Change your upload process:** whoever or whatever uploads tickets must now upload to `documents-raw`. A file uploaded to `documents` by mistake is still caught: the next nightly run moves the original to `documents-raw` and masks it.
- **New tickets appear in the chatbot after the nightly run** (11:30 PM mask, 12:00 AM index), as before. Run the workflow by hand to publish sooner.
- **Large first run:** the job retries when Azure AI Language asks it to slow down. A file it still can't check is left untouched and listed under **Failed**; the next run retries it, so just run the workflow again until Failed is 0. Progress is logged every 100 files. Files are processed 6 at a time (`--workers` changes this).
- **PDFs can't be masked.** They are listed in the run log. Convert them to text or Word, or run with **Remove unsupported** to take them out of the chatbot (originals stay in `documents-raw`).
- **Soft delete keeps deleted versions for 14 days.** The unmasked versions removed by the job can be restored by an admin during that time, then they are gone.
- **Restrict `documents-raw`:** check its Access control (IAM) so only the admins who need originals have a Storage Blob Data role there (or above, at account or resource-group level).
- **Still not masked:** screenshots (the model reads images as they are). Next story: screenshot redaction.

## How to check it works (dev)

| Test | Expected |
|---|---|
| Ask a question containing `ravi@contoso.com` and a subscription ID | Answer shows `[EMAIL]` and `[SUBSCRIPTION_ID-xxxx]`; Cosmos DB entry has the same labels |
| Open a ticket from Sources | Client emails, names and IDs are masked; the sections used are still highlighted |
| Download a `.txt` ticket | File is masked |
| Download a PDF | "Downloading original files is turned off…" |
| Ask "How do I configure a Cisco ASA firewall?" | "Not found" notice; question logged with `not_found: true` |
| Log stream | No question text in knowledge-gap lines |
| Open a ticket file in `documents` in the portal | Client emails, names and IDs are labels; the original is in `documents-raw` |
| Masking workflow log | Counts of masked files, PDFs listed, "Started indexer document-indexer" |
| GitHub Actions | "Run tests" step shows 27 passed |
