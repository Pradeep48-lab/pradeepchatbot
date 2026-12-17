# This package: production, still on gpt-4.1 (deploy now)

**Pipeline identity is now a variable.** `deploy.yml` reads the service principal's object ID from the repository variable `GITHUB_ACTION_PRINCIPAL_ID` (as the README already described) instead of a fixed ID, so the same code deploys to any tenant. The run stops with a clear error if the variable is missing.


**Microsoft Learn on every answer.** `learnMcpMode` now defaults to `always`: every question (masked) is also searched on Microsoft Learn, and the "General Azure guidance" section is based on those pages with links. This adds about $18–41 a month for 20 engineers on working days ($20–45 on the new models) instead of $2–10, and 1–3 seconds per answer. To go back to "only when our tickets don't cover it", set `learnMcpMode` to `fallback` in infra/main.bicep (or the App Service setting `LEARN_MCP_MODE` for a quick test) and run deploy.yml.


A second package, `chatbot-v4-new-models-gpt62sol.zip`, has the same code with the new models switched on; deploy it before 14 April 2027. Or switch this one with `USE_NEW_MODELS=true` as below: the result is the same.

The chatbot keeps using **gpt-4.1** (`chat`) and **gpt-4.1-mini** (`chat-mini`) until you switch. Everything needed for the new models (GPT-6.2 Sol, GPT-5.4 mini) is in the code, behind one setting.

| | Today (`useNewModels = false`, default) | After the switch (`useNewModels = true`) |
|---|---|---|
| Answers | `chat`: gpt-4.1 (2025-04-14) | `chat-v2`: gpt-6.2-sol (2026-11-17) |
| Helper tasks | `chat-mini`: gpt-4.1-mini (2025-04-14) | `chat-mini-v2`: gpt-5.4-mini (2026-03-17) |
| Settings sent | temperature, as before (`*_REASONING_EFFORT = off`) | reasoning effort `low` / `none` |
| Deployed | old models only | new models, plus the old ones while `keepOldModels = true` (for rollback) |
| Cost, 20 engineers, working days | about $300–615 a month (most likely ~$405) | about $340–665 (most likely ~$445) |

**Switch before 14 April 2027.** gpt-4.1 and gpt-4.1-mini retire that day, and every request to them fails from then on, so the switch must happen *before* that date, not after. Plan: switch in dev in February 2027, production in March.

**How to switch** (no code change):
1. GitHub → Settings → Secrets and variables → Actions → Variables: add `USE_NEW_MODELS` = `true`.
2. Check Azure OpenAI quota in Foundry for 50K TPM of each new model (Global Standard).
3. Run deploy.yml. It deploys `chat-v2` and `chat-mini-v2` and points the app at them.
4. Ask 5–10 known questions and compare with the old answers.

**Switch back** (until 14 April 2027): set `USE_NEW_MODELS` to `false` and run deploy.yml, or for an instant switch without a deploy, set the App Service settings `AZURE_OPENAI_CHAT_DEPLOYMENT=chat`, `AZURE_OPENAI_FAST_DEPLOYMENT=chat-mini`, `AZURE_OPENAI_CHAT_REASONING_EFFORT=off`, `AZURE_OPENAI_FAST_REASONING_EFFORT=off`.

**After the switch:** delete `chat` and `chat-mini` in the portal once you no longer need to switch back (they stop working on 14 April 2027).

Checked: Bicep builds with no warnings; the real app run on stand-in gpt-4.1 models sends exactly the old settings (temperature 0.3 / 0, 2,000-token answers, no reasoning setting) with no refusals; 22 tests pass. The model sections further down describe the switched state.

---

# Latest change (v4): Front Door + WAF, private network, Microsoft Learn for general guidance

## What changes

| Area | Before | After |
|---|---|---|
| Chatbot address | `https://<app>.azurewebsites.net`, open to the internet | **`https://<app>-<random>.z01.azurefd.net`** through Azure Front Door (Standard) with a WAF. The old address returns 403. |
| App Service | Anyone could reach it | Only **our** Front Door: service tag `AzureFrontDoor.Backend` **and** this profile's `X-Azure-FDID`. Joins a VNet (`snet-app`) to reach the services privately. |
| Storage, AI Search, Azure OpenAI, Cosmos DB | Public endpoints (sign-in still required) | **Closed to the internet.** The app uses **private endpoints** (`snet-pe`) and private DNS. Only `adminIpRanges` (if you set any) can reach them directly. |
| General guidance | Written from the model's memory | Uses **Microsoft Learn** (official docs, with links) when our tickets don't cover the question (`learnmcp.py`) |

## Front Door WAF (Standard: custom rules)

Front Door Standard does **not** offer Microsoft's managed Default Rule Set or bot protection; those need Premium (about $330/month; the profile can be upgraded later without downtime). The policy in `infra/modules/frontdoor.bicep` uses custom rules, mode **Prevention**:

| Rule | What it blocks |
|---|---|
| `RateLimitPerIp` | More than 300 requests a minute from one IP (`wafRateLimitPerMinute`) |
| `BlockScannerPaths` | `/.env`, `/.git`, `wp-admin`, `phpmyadmin`, `/etc/passwd`, `/cgi-bin/`, `/actuator`, ... |
| `BlockUrlInjection` | `<script`, `javascript:`, `onerror=`, `union select`, `../` in the URL |
| `AllowListedCountries` | Everyone outside `allowedCountries` (only if you set it, e.g. `["IN"]`) |

The rules look at the URL only, never the chat message body, so an engineer pasting a SQL error into a question is not blocked. To test without blocking anyone first, deploy with `wafMode=Detection` and check Front Door → WAF logs.

## Private network

`infra/modules/network.bicep`: VNet `10.20.0.0/16` with `snet-app` (App Service integration) and `snet-pe` (private endpoints), plus private DNS zones for blob, Search, OpenAI and Cosmos DB. The app's settings don't change: the normal service names resolve to private IPs inside the VNet.

| Service | Public access | Who else gets in |
|---|---|---|
| Storage | Denied by default | AI Search indexer (resource instance rule, managed identity); `adminIpRanges` |
| AI Search | Off (or only `adminIpRanges`) | GitHub runner, **only while `setup_search.py` runs** (deploy.yml opens and closes it) |
| Azure OpenAI | Denied by default | AI Search as a trusted Azure service (indexer embeddings, query vectorizer); `adminIpRanges` |
| Cosmos DB | Off (or only `adminIpRanges`) | `adminIpRanges` |

The deployment (Kudu/SCM) site stays reachable so GitHub Actions can deploy with OIDC; username/password publishing remains off.

## Microsoft Learn (`src/app/learnmcp.py`)

- Calls Microsoft's public Learn MCP server (`https://learn.microsoft.com/api/mcp`, tool `microsoft_docs_search`, no sign-in, free).
- Only when retrieval confidence is `none` or `low` (`LEARN_MCP_MODE=fallback`, `LEARN_MCP_WHEN=none,low`). `always` or `off` also possible (Bicep `learnMcpMode`).
- Sends only the **masked** search query. Nothing from our tickets leaves.
- Passages go to the model in a delimited, untrusted `<microsoft_learn>` block; the "General Azure guidance" section ends with "Microsoft Learn:" links. Only `https://learn.microsoft.com/` links are kept.
- Fails open: on an error or 8-second timeout the answer is written as before, and Learn is skipped for 5 minutes.
- Also fixed: `neutralise_tags` now also strips fake `<conversation_notes>` / `<microsoft_learn>` tags.

## Extra cost (about $70 a month)

| Item | Monthly |
|---|---|
| Front Door Standard base fee (custom WAF rules included) | $35 + small per-request and data charges |
| 4 private endpoints | about $29 (about $7.30 each) + $0.01/GB |
| 4 private DNS zones | about $2 |
| VNet, VNet integration (B1) | $0 |
| Microsoft Learn MCP service | $0 (free) |
| Microsoft Learn passages read by the model (up to ~1,900 tokens a question) | about $2–11 with `fallback` (10–25% of questions uncovered, estimate); about $20–45 and 1–3 s per answer with `always` |

## Before you deploy (dev first)

1. **Optional: GitHub variable `ADMIN_IP_RANGES`** (Settings → Secrets and variables → Actions → Variables), a JSON list of your office/VPN public IP ranges, e.g. `["203.0.113.0/24"]`. Without it, nobody can upload tickets in the portal, open Cosmos Data Explorer or browse the search index from outside the VNet. You can add it later and re-run deploy.yml.
2. Plan a quiet time: while the firewalls and private endpoints are created, the app can fail requests for a few minutes.

## After deploy.yml

1. **Add the sign-in redirect URI** shown in the run summary (`signInRedirectUri`, `https://<frontdoor-host>/.auth/login/aad/callback`) to the app registration: Entra ID → App registrations → the app → Authentication → Web → Add URI. Without it, sign-in fails.
2. Wait 10–20 minutes for Front Door to come online, then open `chatbotUrl` from the run summary. Tell users the new address.
3. Check: the old `azurewebsites.net` address returns 403; `https://<frontdoor-host>/.env` returns 403 (WAF); a normal question works.
4. Cosmos DB Data Explorer: run it from an IP in `ADMIN_IP_RANGES`. If it still refuses, Cosmos DB → Networking → "Add Azure Portal middleware IPs".

## Rollback

Front Door can be bypassed by removing the App Service access restriction (App Service → Networking → Access restrictions). For the data services, set Networking → Public network access back to "All networks". Re-running the previous release's deploy.yml restores everything.

## Tests

22 tests (8 masking, 9 model settings, 5 Learn MCP against a fake MCP server, JSON and SSE replies). Also checked: Bicep build with no warnings; the real app end to end with stand-in services, confirming Learn is called only for an uncovered question, with the masked query, and that a fake tag inside a Learn passage is neutralised; the firewall JSON deploy.yml sends, with and without admin IPs.

---

# Latest change: new models (GPT-6.2 Sol and GPT-5.4 mini) and platform updates

gpt-4.1 and gpt-4.1-mini (version 2025-04-14) are deprecated and retire on **14 April 2027**; after that the chatbot would stop answering. This release moves to their replacements and clears the deprecation warnings in the pipelines.

## Models

| Deployment | Model | Used for | Setting |
|---|---|---|---|
| `chat-v2` (new) | gpt-6.2-sol, 2026-11-17 | Answers, follow-up suggestions | `AZURE_OPENAI_CHAT_REASONING_EFFORT` = `low` |
| `chat-mini-v2` (new) | gpt-5.4-mini, 2026-03-17 | Follow-up rewriting, memory summaries, knowledge-base question check | `AZURE_OPENAI_FAST_REASONING_EFFORT` = `none` |
| `chat`, `chat-mini` (old, kept) | gpt-4.1, gpt-4.1-mini | Rollback only | `keepOldModels=true` in Bicep |

- **New deployments beside the old ones.** Bicep adds `chat-v2` and `chat-mini-v2` and points the app at them. The old deployments stay, so rolling back is an app-setting change (below), not a redeploy. Both new deployments use `NoAutoUpgrade`, so Azure never changes the model version without a deploy.
- **Model settings (`src/app/models.py`, new).** Every model call now goes through one helper:
  - Reasoning models reject `temperature`: it is sent only with reasoning effort `off` (gpt-4.1) or `none`.
  - gpt-6.2-sol does not accept `none`; `low` is its cheapest setting.
  - Thinking tokens count against `max_completion_tokens`, so with effort `low` or higher the limit is raised by `REASONING_TOKEN_ALLOWANCE` (2,000) and answers are not cut short. You pay only for tokens used.
  - Safety net: if Azure refuses `temperature` or `reasoning_effort` for a deployment, the call is retried once without it and the app remembers that until it restarts (warning in the log: `does not accept 'temperature'`). Azure's gpt-5.4-mini refuses `temperature=0`, so expect that warning once after each restart; it is harmless.
- **v1 API.** The app now calls `https://<openai>.openai.azure.com/openai/v1/` with its managed identity (no keys, no dated `api-version`). The older dated API doesn't accept `reasoning_effort`. Rollback: app setting `AZURE_OPENAI_API_VERSION=2024-10-21`.
- **Startup log** shows which deployments and settings are in use: `Azure OpenAI: API v1, chat deployment 'chat-v2' (reasoning effort low) …`.
- **Unchanged:** prompts, search, masking (`pii.py`), citations, history, rate limits, `MAX_ANSWER_TOKENS` (2,000 tokens of answer text), the embedding model and the search index (no re-indexing).

**Cost:** about $325–360 a month for 20 engineers × 15 questions on working days (was about $310). Input is the same price ($2 per 1M tokens); output is $10 instead of $8, plus a few hundred thinking tokens per answer at effort `low`.

## Pipelines and runtime

| Item | Before | After | Why |
|---|---|---|---|
| actions/checkout | v4 | v7 | Node 20 removed from GitHub runners |
| actions/setup-python | v5 | v7 | Node 20 removed |
| actions/setup-node | v4, Node 20 | v7, Node 24 | Node 20 end of life; Tailwind output tested identical |
| azure/login | v2 | v3 | Node 24 release; same OIDC inputs |
| azure/arm-deploy | v2 | `az deployment group create` | No Node 24 release exists; the Azure CLI is on the runner already |
| azure/webapps-deploy | v3 | v3 (unchanged) | Already runs on Node 24 |
| Python (workflows + App Service) | 3.11 | 3.13 | 3.11 ends October 2027; all tests pass on 3.13 |
| gunicorn | `>=23` (unpinned) | `==27.0.1` | Every library is now pinned; app start tested |
| deploy.yml search-setup libraries | unpinned | pinned to `requirements.txt` versions | Same reason |

The `punycode`, `Buffer()` and `url.parse` warnings in the deploy log come from inside `azure/webapps-deploy` and are harmless.

## Tests

17 tests (8 masking + 9 new model-setting tests). Also checked: Bicep build; the real app end to end with fake models that enforce gpt-6.2-sol and Azure gpt-5.4-mini rules (streamed and normal answers, follow-ups, knowledge-base list, suggestions, memory summary); the exact request sent on the v1 path; gunicorn 27 start-up; Tailwind on Node 24.

## Deploy order

1. Check quota: **Foundry → Quotas** in East US needs 50K TPM free for gpt-6.2-sol and for gpt-5.4-mini (Global Standard). Lower `chatCapacity` / `fastCapacity` in `openai.bicep` if needed.
2. Push to main, run **deploy.yml** (adds the new deployments and app settings, sets Python 3.13), then **deploy_app.yml**.
3. Check the log stream for `Azure OpenAI: API v1, chat deployment 'chat-v2'`, then ask 5–10 known questions and compare with the old answers.
4. Watch **Cost Management** for 2–3 days.

## Rollback (no redeploy)

App Service → Environment variables → set:
`AZURE_OPENAI_CHAT_DEPLOYMENT=chat`, `AZURE_OPENAI_FAST_DEPLOYMENT=chat-mini`, `AZURE_OPENAI_CHAT_REASONING_EFFORT=off`, `AZURE_OPENAI_FAST_REASONING_EFFORT=off` → Apply (the app restarts). Note: the next run of deploy.yml sets them back to the new models.

## Later

Before 14 April 2027, once the new models are proven: deploy with `keepOldModels=false` and delete the `chat` and `chat-mini` deployments in the portal (Bicep does not delete them).

---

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
