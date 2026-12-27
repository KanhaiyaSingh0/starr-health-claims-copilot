# Starr Health Claims Copilot

Starr Health Claims Copilot includes multi-document claim intake, evidence-backed fraud signals, deterministic policy adjudication, and an optional policy reasoning layer. OCR/extracted facts remain untrusted until reviewed. The deterministic engine is the only source of payable amounts and returns `query` with no payable amount when required adjudication inputs are missing.

## Production readiness and deployment status

**Live application URL: not deployed.** The repository contains a Render Blueprint and production Docker image, but no public deployment or live smoke test has been completed. Deployment requires an authorized Render workspace, secret values, and provisioned policy PDFs. Do not treat the example hostname as live. A local image build was attempted but could not reach the unavailable Docker Engine; build the image in CI or on a host with Docker before provisioning.

The zero-cost demonstration target is one free Render Docker web service, Neon free PostgreSQL, and a private Cloudflare R2 bucket for all uploaded claim documents and policy PDFs. The image builds the React UI and serves it from FastAPI on the same origin. Render's filesystem is treated as ephemeral; the production configuration requires S3-compatible object storage and does not fall back to local files. Render free services may spin down, so in-process jobs can be delayed or interrupted. Free-tier quotas, availability, and provider terms can change; exceeding a provider's limits may incur charges.

`render.yaml` requests `DATABASE_URL`, R2 credentials, and other secrets interactively (`sync: false`) and generates the signing key; it contains no credentials or paid database/disk resources. The officer and admin usernames are `demo-officer` and `demo-admin`; set their 12+ character passwords in the protected prompts. Policy PDFs are not included in Git or the image; upload them to the configured R2 policy prefix.

### Deployment environment

Required for production:

| Variable | Purpose |
|---|---|
| `APP_ENV=production` | Enables production validation and disables API docs/debug |
| `DATABASE_URL` | Externally supplied Neon PostgreSQL URL; `postgres://` is normalized to psycopg |
| `OBJECT_STORAGE_BACKEND=s3` | Required in production; local storage is development/test-only |
| `OBJECT_STORAGE_ENDPOINT_URL` | Cloudflare account S3 endpoint, using HTTPS |
| `OBJECT_STORAGE_BUCKET` | Private R2 bucket containing claim objects and policy PDFs |
| `OBJECT_STORAGE_ACCESS_KEY_ID`, `OBJECT_STORAGE_SECRET_ACCESS_KEY` | R2 S3 API token credentials; set only as protected deployment secrets |
| `OBJECT_STORAGE_REGION=auto` | Cloudflare R2 signing region |
| `OBJECT_STORAGE_PREFIX` | Prefix separating this app's `claims/` and `policies/` keys |
| `AUTH_SIGNING_KEY` | At least 32 random characters; signs expiring sessions and evaluation status keys (status keys remain valid until key rotation) |
| `AUTH_COOKIE_SECURE=true` | Secure, HttpOnly session cookie over HTTPS |
| `AUTH_BOOTSTRAP_ADMIN_USERNAME`, `AUTH_BOOTSTRAP_ADMIN_PASSWORD` | First admin account, created only if absent |
| `AUTH_DEMO_OFFICER_USERNAME`, `AUTH_DEMO_OFFICER_PASSWORD` | Challenge officer account, created only if absent |
| `TRUSTED_HOSTS` | Exact public hostnames accepted by the backend |
| `CORS_ALLOWED_ORIGINS` | Explicit HTTPS origins only; same-origin UI needs no extra origin |

Optional integrations:

| Variable | Purpose |
|---|---|
| `EVALUATION_API_ENABLED` | Defaults to `false`; set `true` only when the public challenge hook is required |
| `SOAP_ENDPOINT_URL`, `SOAP_USERNAME`, `SOAP_PASSWORD` | SOAP sandbox configuration; credentials never reach the browser |
| `POLICY_REASONING_ENABLED`, `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` | Optional policy explanation provider; disabled by default |
| `MAX_UPLOAD_BYTES`, `MAX_UPLOAD_FILES`, `MAX_TOTAL_UPLOAD_BYTES` | Enforced upload limits |

For a local officer login, copy `.env.example` to `.env`, generate a private `AUTH_SIGNING_KEY` (for example, `python -c "import secrets; print(secrets.token_urlsafe(48))"`), and set unique bootstrap usernames and 12+ character passwords. Initial accounts are not reset on every restart; use the admin API to rotate passwords. Never commit `.env`.

`POST /api/eval/claims` remains unauthenticated when enabled to preserve the challenge request. Its returned status URL includes an unguessable signed key, so polling does not expose a claim by enumerable `claim_id` alone. Keep evaluation data synthetic and disable the hook when it is not needed.

The hook defaults to disabled in application settings and [.env.example](./.env.example). The Render Blueprint explicitly sets `EVALUATION_API_ENABLED=true` for challenge evaluation; change it to `false` for a deployment that should not expose the public hook.

### Configure Neon and Cloudflare R2

Create a Neon PostgreSQL database and set its SSL-enabled connection string as Render's `DATABASE_URL` secret. Do not put it in the repository or Blueprint.

Create a private R2 bucket and an R2 S3 API token scoped to that bucket with object read/write permissions. Set `OBJECT_STORAGE_ENDPOINT_URL` to `https://<account-id>.r2.cloudflarestorage.com`, then set the bucket and access-key values in Render's protected environment settings. Use `OBJECT_STORAGE_REGION=auto` and the Blueprint's `OBJECT_STORAGE_PREFIX`. Production startup rejects local storage or incomplete R2 configuration; readiness checks both PostgreSQL and R2 access.

Startup also validates existing `documents.storage_path` and `policy_sources.source_reference` values against the configured R2 bucket and prefixes. It fails with a count-only migration error rather than treating local filesystem paths as object keys. For an existing local-backed database, keep `OBJECT_STORAGE_BACKEND=local` until a controlled offline migration is complete: back up the database and source files; upload every document to `{prefix}/claims/{claim_id}/{document_id}.{extension}` and every policy PDF under `{prefix}/policies/`; verify each R2 object's byte length and SHA-256 against its database record; then update `documents.storage_path` and `policy_sources.source_reference` in a database transaction to the verified object keys/references. Restart with S3 enabled and confirm startup validation succeeds. No automated local-to-R2 migration command is provided; do not switch a populated database before completing and verifying this procedure.

The policy PDFs are not automatically seeded. With AWS CLI configured under a local profile (use `aws configure --profile starr-r2` to enter credentials interactively), upload the authorized source files from the Git-ignored directory:

```powershell
$endpoint = "https://<account-id>.r2.cloudflarestorage.com"
$bucket = "<private-bucket-name>"
$prefix = "starr-health-claims-copilot"
$profile = "starr-r2"
aws s3 cp .\data\challenge_dataset\policies\smart_policy_wording.pdf "s3://$bucket/$prefix/policies/smart_policy_wording.pdf" --endpoint-url $endpoint --region auto --profile $profile
aws s3 cp .\data\challenge_dataset\policies\family_policy_wording.pdf "s3://$bucket/$prefix/policies/family_policy_wording.pdf" --endpoint-url $endpoint --region auto --profile $profile
aws s3 cp .\data\challenge_dataset\policies\senior_policy_wording.pdf "s3://$bucket/$prefix/policies/senior_policy_wording.pdf" --endpoint-url $endpoint --region auto --profile $profile
aws s3 ls "s3://$bucket/$prefix/policies/" --endpoint-url $endpoint --region auto --profile $profile
```

Restart the Render service after upload. Startup retrieves PDFs from the R2 `policies/` prefix and stores page-level clause text and SHA-256 provenance in PostgreSQL. Verify `policy_source_ingested` events in the logs. The service can start with an empty prefix, but citations remain unavailable until the policy objects are present. Annexure II was not supplied.

## Prerequisites

- Python 3.11 or newer
- Node.js 20 or newer and npm
- Local OCR is RapidOCR with ONNX Runtime; Tesseract is not required

## Run locally

From the repository root:

```powershell
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Set a signing key and bootstrap admin/officer credentials in .env.
python -m uvicorn backend.app.main:app --reload --port 8000 --no-access-log
```

In another terminal:

```powershell
Set-Location frontend
npm install
npm run dev
```

Open `http://localhost:5173`. API documentation is at `http://localhost:8000/docs`.

### Container deployment

The Docker image builds the frontend, runs one Uvicorn worker, disables access logs (challenge status keys are present in the poll URL), drops to a non-root account, and serves the built UI/API from one origin. It has no persistent-volume setup. Temporary local files are used only while validating uploads and processing OCR; originals are stored in R2. Render health checks use `/readyz`, which verifies PostgreSQL and configured object-store access; `/health` is a liveness-only response. Use the checked-in `render.yaml` Blueprint and supply the external Neon/R2 settings.

The SQLAlchemy startup initializer creates tables for a new deployment and bootstraps configured users. It is **not a schema migration system**; before a long-lived upgrade path, adopt Alembic and test forward migrations. PostgreSQL is required by production settings. SQLite is only for local development.

Neon PostgreSQL stores claim, extraction, fraud, adjudication, policy-citation, user, and core-submission records. R2 stores claim originals and policy PDFs. The local filesystem backend is available only for development/tests; production startup refuses it. The application still processes jobs in-process and keeps SOAP tokens in memory. Keep one instance/worker; free-service restarts can interrupt jobs. Durable queueing and coordinated SOAP sessions are future reliability work.

## Database and configuration

Copy `.env.example` to `.env` to override local settings. SQLite defaults to `storage/starr_claims.db`; with `OBJECT_STORAGE_BACKEND=local`, uploads and policies use `UPLOAD_DIR` and `POLICY_SOURCE_DIR`. Production requires an external PostgreSQL `DATABASE_URL` and `OBJECT_STORAGE_BACKEND=s3`. Tables are initialized with SQLAlchemy `create_all`. The evaluation API is disabled unless `EVALUATION_API_ENABLED=true`.

The challenge dataset under `data/` is excluded from Git. Dataset inventory is documented in [docs/dataset-inspection.md](./docs/dataset-inspection.md), and policy interpretation is in [docs/policy-rules-analysis.md](./docs/policy-rules-analysis.md).

## APIs

### Ingestion

- `POST /api/claims` — upload multiple PDF/PNG/JPG files.
- `GET /api/claims` — list claims.
- `GET /api/claims/{claim_id}` — extracted data and page-level provenance.
- `GET /api/claims/{claim_id}/documents` — document status and classification.
- `GET /api/jobs/{job_id}` — processing status/progress/errors.

### Adjudication

- `POST /api/claims/{claim_id}/adjudicate` — adjudicate a processed claim using explicit verified plan, core-system facts, exclusion/integrity assessments, and categorized bill lines. Admission/discharge dates, diagnosis, gross amount, and discharge-summary text can be filled from stored extraction/page text when unambiguous. Bill-line categories and policy/core facts are never guessed from raw OCR.
- `POST /api/eval/claims` — challenge-compatible remote-document hook, controlled by `EVALUATION_API_ENABLED` (disabled by default).
- The prior structured evaluation request is also supported at `POST /api/eval/claims`; it retains the synchronous adjudication response and audit `status_url`.

#### Challenge evaluation contract

Send exactly these fields to `POST /api/eval/claims`:

```json
{
  "claim_id": "CLM001",
  "policy_number": "POL001",
  "files": ["https://example.com/claim.pdf"],
  "network": true
}
```

The request queues remote document retrieval and extraction and returns a `status_url`. Poll that exact URL with `GET`; it carries a signed, unguessable `status_key` query parameter so another caller cannot enumerate a claim by its `claim_id`. Treat the URL as a bearer credential and do not log or share it. The response includes the required `status` and `result` fields below, plus audit metadata and the existing deterministic calculation details. The result preserves `decision`, `payable_amount`, and all existing calculation fields while including `fields`, `fraud_flags`, and `claim_type`.

```json
{
  "status": "queued",
  "result": {
    "decision": "query",
    "payable_amount": 0,
    "fields": {
      "patient_name": null,
      "admission_date": null,
      "discharge_date": null,
      "diagnosis": null,
      "total_billed": null
    },
    "fraud_flags": [],
    "claim_type": "unknown"
  }
}
```

Statuses progress through `queued`, `processing`, `ready`, or `failed`; `claim_type` may be `inpatient`, `daycare`, or `unknown` when source information is insufficient. `network` is copied from the hook request into `network_status` for the same adjudication engine. A review/query has no authorized payable amount, so the compatibility response represents it as numeric `0`; check `decision` before treating that value as a payment.

Remote URLs are restricted to HTTP(S) on standard ports, resolved addresses must all be public, connections are pinned to a validated public IP, and redirects are rejected. Per-file and combined size limits use the upload settings; downloads have a configurable timeout (`EVALUATION_DOWNLOAD_TIMEOUT_SECONDS`, default 15 seconds). Repeated identical requests for a `claim_id` reuse the same job; a different payload with that claim ID returns `409`.

The supplied policies and dataset do not map `policy_number` to a policy plan or supply the additional policy/core facts required by the rules engine. Such hook submissions are therefore stored and processed, but the engine returns `query` rather than inventing a plan or payable amount. Once extraction completes, the hook also returns the applicable deterministic fraud signal names in its existing `fraud_flags` field.

## Policy reasoning and source citations

The three supplied policy PDFs are ingested at database initialization. The service stores each source filename/reference, SHA-256 digest, policy name/UIN, page count, ingestion status/warnings, and extracted clause text with its clause/section number and original PDF page. Startup ingestion is idempotent for an unchanged source file. An unextractable page or clause is reported as a warning; no missing wording is synthesized.

Clause lookup uses keyword-overlap retrieval, constrained to the explicitly selected plan or policy identifier. The challenge `policy_number` is opaque and is never mapped to Smart, Family, or Senior by inference. The supplied Family and Senior wording share UIN `STHHLIP26001V06`; requests using that UIN without an explicit plan return an ambiguity/review outcome. Every returned citation is checked against its stored record, file hash, page, clause number, and exact text in the source PDF.

Policy PDFs are limited to 25 MiB in both local and R2 storage. Citation verification reuses each source's bytes for the duration of one reasoning operation, while rechecking its digest and cited page text. Claim objects are size-limited on download and checked against their recorded upload size and SHA-256 before OCR.

`POST /api/claims/{claim_id}/adjudicate` and the existing structured `AdjudicationRequest` form of `POST /api/eval/claims` return a separate top-level `policy_reasoning` object on the adjudication run. It includes a status, explanation, source-verified citations, supporting claim facts, missing information, and review/query indicators. Policy reasoning is persisted separately from the deterministic result. The asynchronous challenge request (`claim_id`, `policy_number`, `files`, `network`) and its GET status/result contract are unchanged.

LLM reasoning is **disabled by default**. To opt in, configure `POLICY_REASONING_ENABLED=true`, `LLM_PROVIDER=openai_compatible`, `LLM_API_KEY`, and the desired `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_TIMEOUT_SECONDS`. No credentials are committed. Automated tests inject a mock provider and do not call an external model. Direct patient/hospital/member identifiers are excluded from the provider payload. Enabling an external provider may still send claim dates, diagnosis, age, and other supplied clinical/financial facts; use only a provider and deployment approved for that data. When disabled, unconfigured, unavailable, ambiguous, or unsupported by the supplied policy text, the service returns an explicit review/query state rather than a generated policy conclusion.

The model receives source clauses, claim facts, and a deterministic rule summary. Its structured output may reference only retrieved clause IDs and supplied fact IDs; those references are validated before persistence. Citations are constructed from the stored PDF records, not model-produced citation text. The provider schema has no payable amount field, and model output never modifies the decision, deductions, or payable amount. M7 effective-date changes are challenge instructions, not policy-PDF clauses, and are not emitted as PDF citations. Annexure II is referenced in supplied wording but was not provided, so questions requiring its procedure list require officer review.

## SOAP core-system integration

The configured adapter uses SOAP 1.1 at `SOAP_ENDPOINT_URL`. The sandbox root and `?wsdl` currently return its operation documentation rather than WSDL XML. The published contract specifies namespace `http://starrhealth.example/core/v1` and these operations:

| Operation | Request fields | Response fields |
|---|---|---|
| `Login` | `Username`, `Password` | `SessionToken` (observed sandbox response also has `ExpiresInSeconds`) |
| `GetPolicy` | `SessionToken`, `PolicyNumber` | `PolicyNumber`, `Plan`, `MemberName`, `Age`, `Gender`, `DateOfBirth`, `SumInsured`, `FirstPolicyStartDate` |
| `SubmitClaimDecision` | `SessionToken`, `ClaimId`, `Decision`, `PayableAmount`, `Remarks`, `RequestId` | `ReferenceNumber`, `Status` |
| `GetClaimStatus` | `SessionToken`, `ClaimId` | `Status`, `ReferenceNumber`, `PayableAmount` |

The adapter sends the documented operation name in `SOAPAction`. Login was verified against the sandbox, as were authenticated `GetClaimStatus` and synthetic `SubmitClaimDecision` calls. The session expires after 300 seconds or 25 authenticated operations; the adapter refreshes before expiry/call limit and once after `SESSION_EXPIRED`. `SYSTEM_BUSY` receives bounded exponential retries. `RequestId` is persisted and reused because the sandbox documents it as the idempotency key. A timeout or malformed submit response is not blindly replayed: the service queries `GetClaimStatus` and records `reconciliation_required` when the response cannot be tied to that RequestId.

An officer must explicitly select and confirm a final decision and payable amount. No AI recommendation is auto-submitted. The submission record separately retains the adjudication recommendation, officer decision/amount, and core acknowledgement. Policy number is retained in the local audit, but `SubmitClaimDecision` has no policy-number field; it is not added to the SOAP request. `GetPolicy` is supported by the adapter, but is not exposed as an unauthenticated member-data endpoint.

Core integration endpoints:

- `POST /api/claims/{claim_id}/core-submissions` — submit an explicit officer confirmation associated with an adjudication run. The request requires `adjudication_run_id`, `decision`, `payable_amount`, `officer_confirmed: true`, and optionally `policy_number` and `remarks`.
- `GET /api/claims/{claim_id}/core-submissions/latest` — retrieve AI recommendation, officer decision, core acknowledgement, attempts, and status (`not_submitted`, `pending`, `submitted_successfully`, `submission_failed`, or `reconciliation_required`).
- `POST /api/core-submissions/{submission_id}/retry` — retry a failure only when marked `retry_eligible`, using the original RequestId; an uncertain result is queried first.
- `POST /api/core-submissions/{submission_id}/reconcile` — query core status after an uncertain outcome without automatically claiming that a non-correlated status belongs to this request.

The sandbox’s `GetClaimStatus` operation does not return `RequestId`; consequently a reference/status snapshot after timeout cannot prove which submission it acknowledges. Such cases remain `reconciliation_required` for officer review. Repeating the same `RequestId` is safe per the documented sandbox contract. `SYSTEM_BUSY`, refreshed-session failures, and configuration failures are retry-eligible; policy-not-found and invalid-request faults are not. Pending submissions found at application startup are also marked for reconciliation. SOAP tokens are held in memory only and are never logged. Configure SOAP credentials in the ignored local `.env` or protected deployment environment variables, never in source control. The sandbox integration test submitted only a synthetic decision for INR 1.23, with no patient information; the core acknowledged `RECORDED`, and `GetClaimStatus` returned `DECIDED` with a matching reference and amount.

Officer and administrator actions are authenticated and role-checked. The operator must still provision HTTPS, unique secrets, and access to an authorized policy-source directory before exposing the service. Background processing and SOAP session state remain in-process; use exactly one instance/worker until durable jobs and coordinated sessions are added.

## Fraud detection and officer review

Fraud analysis runs after document extraction and persists findings in `fraud_findings`; it does not alter adjudication or automatically reject claims. The implemented signals are:

- `duplicate_bill`: SHA-256-identical documents across claims, normalized bill-number matches, and matching extracted hospital/date/amount/patient details. Repeated documents within a claim are not treated as cross-claim duplicates.
- `impossible_dates`: discharge before admission, bill/treatment dates outside a documented admission-to-discharge period, dates of birth after admission, and conflicting extracted admission/discharge values. Missing dates are not flagged.
- `total_mismatch`: compares a unique extracted bill total with the sum of extracted line items using `Decimal` and a ₹0.01 tolerance. It runs only when amount-like rows on bill documents were completely parsed.
- `name_age_mismatch`: compares patient names, age, and date of birth across documents. Similar names/initials are tolerated conservatively; age differences under 3 years and date-of-birth differences up to 31 days are not flagged. Missing values are not treated as mismatch evidence.

Each finding stores its exact flag, severity, explanation, source document/page references, extracted values, and a 0–1 evidence-confidence score derived from extraction confidence (exact SHA-256 matches use 1.0). These are suspicious signals, not confirmed fraud. `GET /api/claims/{claim_id}` includes findings. Authenticated officers can record `not_fraud`, `confirmed_fraud`, or `escalated` with an optional note through `POST /api/claims/{claim_id}/fraud-findings/{finding_id}/review`; admins manage accounts but do not receive claim access by default.

For a complete request schema, use the interactive API documentation. Monetary inputs are Decimal values sent as JSON decimal strings. Relevant inputs include plan, admission and discharge dates, first policy start date and continuity confirmation/current-period start date for specific-condition waits, illness onset/accident status, age at admission, sum insured and available balance, categorized bill lines, room type/days, cataract eyes and per-line cataract-related assessments, day-care Annexure II confirmation, network status, exclusion flags, and document-integrity assessment. Cataract claims require verified cataract-related classification for each bill line so the per-eye sub-limit covers all charges, as specified by §4.3. Specific-condition claims with unknown continuity require review; if coverage was interrupted, the current uninterrupted period's start date is required to determine the 24-month wait.

## Policy rules and M7

The policy values below were read from the supplied one-page PDFs and are detailed with clause/page citations in [policy-rules-analysis.md](./docs/policy-rules-analysis.md):

| Policy | Normal / ICU room cap | Cataract per eye | Existing co-pay |
|---|---|---|---|
| Starr Smart Health | 1% / 2% of sum insured per day | ₹40,000 | 10% from age 61 at admission |
| Starr Family Floater | ₹6,000 / ₹12,000 per day | ₹35,000 | None |
| Starr Senior Care | ₹5,000 / ₹10,000 per day | ₹30,000 | 20% |

The three supplied policies also contain a 30-day initial illness wait (accidents excepted), a 24-month specific-condition wait, the same §5.1 non-payable items, and exclusions for cosmetic treatment, self-inflicted injury, and treatment outside India.

M7 chooses rules from **admission date**:

- Before `2027-01-01`: legacy room/proportionate deductions and policy co-pay; no M7 non-network co-pay.
- On/after `2027-01-01`: “day care” / “day-care” in the discharge summary or same-date admission/discharge classifies `daycare`; daycare skips room-rent capping and proportionate deductions. Non-payables, waiting periods, cataract caps, annual sum-insured limit, and policy co-pay still apply.
- On/after `2027-01-01`: non-network adds 15 percentage points to the policy co-pay, capped at a combined 30%. Co-pay is calculated after applicable deductions and sub-limits.
- A new-version claim with unknown network status is returned for review. The officer workbench provides a network-status selector.
- Unknown daycare Annexure II eligibility is also returned for review; the referenced annex is absent from the supplied PDFs.

All monetary calculations use Python `Decimal`, rounded to paise using `ROUND_HALF_UP`. Calculation entries record original, deduction, remaining amount, rule, explanation, and clause reference. Policy annual availability is applied before co-pay because the wording states co-pay applies after other limits/sub-limits. Confirm remaining-sum-insured accounting with the insurer core before production use.

## Evaluation

Run the 20-claim gold-set audit (requires the ignored challenge dataset):

```powershell
python -m scripts.evaluate_gold_set
```

The script does **not** score missing inputs or substitute gold answers as engine inputs. In the inspected supplied data, all 20 claims are unscorable: the gold set/index do not provide policy-plan mapping, policy start date, line-item categories, accident/illness onset, network status, age, available sum-insured balance, cataract eye count, exclusion/integrity screening, or Annexure II confirmation. As a result, payable amount error, MAE, decision accuracy, and exact amount matches are `null` (not zero or a fabricated score); the engine returns `query` for these incomplete records.

The gold file contains 6 `approve`, 12 `partial`, and 2 `query` labels. A consistency scan found no payable amount above `total_billed`; however, both gold `query` records still contain positive payable amounts: CLM008 (₹43,743, line-total mismatch) and CLM016 (₹40,000, discharge date before admission). The script reports these as source-gold inconsistencies and preserves the supplied labels/amounts unchanged. They cannot be reconciled without challenge-owner guidance.

Run the five synthetic M7 before/after comparisons:

```powershell
python -m scripts.evaluate_m7_cases
```

“Before” uses the reconstructed legacy rule path as a comparison baseline; this repository had no adjudication engine before Phase 3, so it is not a replay from a prior deployed implementation.

| Synthetic case | Legacy before payable | Effective-date after payable | Result |
|---|---:|---:|---|
| Day-care, network | ₹21,000.00 | ₹32,000.00 | New day-care room/proportion exemption |
| Day-care, non-network | ₹21,000.00 | ₹27,200.00 | Exemption, then 15% network co-pay |
| Inpatient, non-network Smart age 61 | ₹21,000.00 | ₹17,500.00 | Existing 10% plus new 15% co-pay after identical room deductions |
| Senior, non-network | ₹80,000.00 | ₹70,000.00 | Combined 35% co-pay capped to 30% |
| Day-care admitted 2026-12-31 | ₹21,000.00 | ₹21,000.00 | Legacy rules preserved before effective date |

The synthetic values are generated from explicit synthetic line items and complete input facts by the script; they are not policy claims or gold-set results.

## Tests

From the repository root:

```powershell
python -m pytest
```

From `frontend/`:

```powershell
npm run typecheck
npm run build
```

Unit tests use synthetic claims. The local challenge dataset is only required for the gold-set audit.

Storage-hardening verification: **189 backend tests passed** with one Starlette/httpx deprecation warning; frontend typecheck/build, Python compilation, Render YAML validation, and `git diff --check` passed. Tests use mocked S3 behavior. Actual Cloudflare R2/Neon connectivity, PostgreSQL-backed startup, a Docker image build, and public deployment remain unverified.

## AI usage disclosure

OCR and field extraction use local PyMuPDF/RapidOCR. Fraud signals and financial adjudication are deterministic Python logic. Optional LLM policy reasoning is disabled by default, receives retrieved source clauses and selected claim facts, and cannot set decisions or payable amounts. No paid LLM API is required for tests.

## Challenge submission description

See [docs/challenge-submission-description.txt](./docs/challenge-submission-description.txt) for a three-line description (under 600 characters).

## Remaining limitations

- The PDFs reference Annexure II, but no annex pages were supplied; day-care coverage needs confirmation.
- Clause splitting and keyword retrieval are deterministic heuristics; there is no semantic search or legal-entailment verifier. Model clause/fact IDs and citation provenance are validated, but officers must review the interpretation.
- A policy plan must be supplied explicitly when a UIN is shared; there is no policy-number-to-plan mapping in the challenge dataset.
- LLM reasoning is optional and requires an explicitly configured provider; provider behavior was tested with mocks, not a live external API. Provider-produced text should be reviewed before operational use.
- The claim index does not map policy numbers to plan names. Plan, age, available sum insured, network status, illness start, and other core-system facts require an authorized source.
- Extraction and OCR are heuristic; bill-category assignments and exclusion/integrity screening require officer verification.
- Fraud checks depend on labeled extraction and available document text. Total mismatch is skipped when documents are incomplete or multiple reported totals make the claim total ambiguous. Bill/treatment dates can legitimately differ from treatment periods, repeated names can refer to multiple people, and heuristic line-item completeness can miss unusual invoice layouts; findings require officer verification and must not be interpreted as proof of fraud.
- The source text does not specify every edge-case calculation ordering or aggregate sum-insured accounting; the adopted sequence is documented and requires core-system confirmation.
- In-process document/background jobs do not resume automatically after a server restart; interrupted core submissions are moved to reconciliation review. Memory-intensive claim/evaluation processing is limited to one active or pending job per process, and new submissions receive HTTP 503 while that slot is occupied. Authentication and role-based claim access are implemented, but login throttling and SOAP sessions are process-local. Durable multi-worker queues and public deployment remain outstanding.
