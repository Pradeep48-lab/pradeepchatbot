# Latest change: Prompt Shields turned off by default

Only signed-in employees use the chatbot, and the AI has no tools that take actions, so Prompt Shields (Azure AI Content Safety) is now **off by default** to save its cost (about $70–245 a month for 20 engineers).

- `infra/main.bicep`: `enablePromptShields` now defaults to `false`. Bicep no longer deploys the Content Safety resource, its role assignment or the `AZURE_CONTENT_SAFETY_ENDPOINT` setting (it is set to empty, and the app skips the check when it is empty).
- No app code changed. Masking (`src/app/pii.py`) is unchanged and still runs at every step.
- Still in place: Azure OpenAI's default content filter (including its jailbreak check on prompts; a rejected prompt shows "Request blocked"), the system prompt's rule to treat sources as untrusted, and masking.
- To turn it back on (for example if external users or AI tools are added): deploy with `enablePromptShields=true`.
- After deploying, delete the existing Content Safety resource (`<OPENAI_ACCOUNT_NAME>-safety`) by hand; Bicep does not delete it.

---

# Latest change: name masking (Azure AI Language) removed

Azure AI Language was removed to save its cost (about $100–500 a month for 20 engineers). Masking now uses the built-in rules only, which still hide emails, phone numbers, Azure IDs (tenant, subscription, app, object, tenant domains), secrets, card, Aadhaar and PAN numbers before the AI, Prompt Shields and the chat history see them. **People's names and street addresses are no longer masked**; this is planned as a separate feature.

Removed: `infra/modules/language.bicep`, the `enablePiiDetection` and `languageName` parameters, the app's Cognitive Services User role on Language, the `AZURE_LANGUAGE_ENDPOINT` app setting, and the Language layer in `src/app/pii.py` (with its 6 tests). 8 tests remain.

The existing Language resource (`rag-service-dev-language`) is not deleted by Bicep: delete it by hand in the portal once this is deployed.

---

# Changes: data protection, attachments, indexer

Current state of the dev chatbot after the December 2026 updates. Push to **main**, then run `deploy.yml` and `deploy_app.yml`.

## What is in place

| Area | What it does | Why |
|---|---|---|
| Question-time masking | Emails, phone numbers, card, Aadhaar and PAN numbers, Azure IDs (tenant, subscription, app, object, `*.onmicrosoft.com`) and secrets are replaced with labels before the AI, Prompt Shields and the chat history see them. Covers the question, ticket sections, whole tickets and data-question answers; the answer is masked as it streams. | Client data and our Azure IDs must not reach the AI |
| Same ID, same label | Each ID gets a stable label such as `[SUBSCRIPTION_ID-7c1e]` (keyed by `PII_LABEL_KEY`) | The AI can tell IDs apart without knowing them |
| Attachments off | Paperclip hidden; pasted or dropped pictures and files refused; the server returns HTTP 400 for any attachment | Pictures can't be masked |
| Knowledge gaps | Any answer that cites none of our files is logged as a gap (`not_found = true`), without the question text in logs | Gaps were being missed |
| Draft reply | `/draft-reply` removed | Not used; could leak one client's details to another |
| Downloads | Viewer and text downloads are masked; binary downloads off (`ALLOW_ORIGINAL_DOWNLOAD`) | Download was a way round the masking |
| Chat history | Deleted after 90 days (Cosmos DB time to live) | Less stored data |
| Search access | AI Search reads only the `documents` container | Least privilege |
| UTF-16 tickets | `decode_text()` reads UTF-8, UTF-16 and older Windows text | Some tickets showed spaced-out letters |
| Indexer | Embedding limit 325K tokens a minute (`embeddingCapacity`); up to 10 unreadable files allowed per run; still nightly at 12:00 AM IST | Runs were timing out after about 100 tickets |
| Tests | 8 automated tests, run by `deploy_app.yml` before every deployment | A failing test stops a bad deployment |

## Storage masking removed

Masking the files in storage and the search index (the `sanitize_documents.py` job, `sanitize.yml` workflow, `documents-raw` container and the GitHub roles it used) was **removed** on 13 Dec 2026 because of its Azure AI Language cost. Tickets are stored as they are in `documents`; upload new tickets there. The AI is still protected by question-time masking.

To finish the removal in Azure:
1. Delete `.github/workflows/sanitize.yml`, `src/scripts/sanitize_documents.py` and `tests/test_sanitize.py` from the repo (copying this folder over the repo does not delete them).
2. Copy the originals back: `az storage blob copy start-batch --account-name ragstdev --source-container documents-raw --destination-container documents --auth-mode login`
3. Let the indexer re-read them (press **Run**, or wait for midnight runs).
4. When a ticket in `documents` shows real details again, delete the `documents-raw` container, the GitHub variable `RAW_CONTAINER_NAME`, and (optional) the GitHub identity's Storage Blob Data Owner/Contributor roles on `ragstdev`. Bicep does not remove these by itself.

## App Service settings (all optional)

| Setting | Default | What it does |
|---|---|---|
| `PII_MASKING` | `true` | Turns all masking on or off |
| `PII_MASK_AZURE_IDS` | `true` | Masks tenant, subscription, app and object IDs |
| `PII_LABEL_KEY` | random at start-up | Set from the GitHub secret `PII_LABEL_KEY` by `deploy_app.yml`; never change it once in use |
| `PII_MASK_IP_ADDRESSES` | `false` | IPs are kept because engineers need them |
| `PII_MASK_SOURCE_VIEWER` | `true` | Viewer and text downloads show masked text |
| `ALLOW_ORIGINAL_DOWNLOAD` | `false` | Allows downloading original binary files |
| `ALLOW_ATTACHMENTS` | `false` | Set by Bicep `allowAttachments`; turn on in dev only |

## How to check it works (dev)

| Test | Expected |
|---|---|
| Ask a question containing `ravi@contoso.com` and a subscription ID | Answer shows `[EMAIL]` and `[SUBSCRIPTION_ID-xxxx]`; Cosmos DB entry has the same labels |
| Open a ticket from Sources | Client emails and IDs are masked in the viewer; names are shown |
| Paste a screenshot | "Pasting pictures or files is turned off…"; no paperclip |
| Ask "How do I configure a Cisco ASA firewall?" | "Not found" notice; logged with `not_found: true` |
| GitHub Actions → deploy_app.yml | "Run tests" shows 8 passed |
