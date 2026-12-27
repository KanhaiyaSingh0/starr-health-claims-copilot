# Architecture

## Phase 7 security and deployment design

### Deployment target (prepared, not deployed)

`Dockerfile` builds a single OCI image in two stages: Node compiles the Vite/React UI, then Python runs FastAPI and serves that UI from the same origin. `render.yaml` describes one Singapore Render free web instance; it provisions no database or disk. Operators supply Neon PostgreSQL through `DATABASE_URL` and private Cloudflare R2 S3-compatible credentials through protected environment variables. No deployment URL exists until an operator provisions these services and confirms secrets.

Persistent records live in Neon PostgreSQL. Claim originals and authorized policy PDFs live in R2 under separate `claims/` and `policies/` prefixes. The application uses the local filesystem only for development/tests and short-lived upload/OCR staging; production settings require the S3 backend and never silently fall back to Render's ephemeral filesystem. The image excludes the challenge dataset and policy PDFs. Upload policy PDFs to R2 and restart to ingest their text, page provenance, source URI, and SHA-256. SQLite and local file storage are development-only.

### Object-storage flow

- Claim uploads retain their existing validation, size limits, SHA-256 calculation, and database records. In S3 mode, validated bytes are uploaded off the async event loop to a generated `{prefix}/claims/{claim_id}/{document_id}.{ext}` key; only a short-lived local staging file is used.
- OCR downloads the object to a bounded temporary file, verifies its recorded byte length and SHA-256 before extraction, then removes that temporary copy. The original remains in R2 across Render restarts. Failed R2 operations never fall back to local persistence.
- Startup validates existing document and policy-source references before processing. Local paths or object references outside the configured bucket/prefix fail startup with counts only; operators must migrate and verify existing rows before switching a populated database from local storage to S3.
- Startup lists PDFs under `{prefix}/policies/`, reads each object with a 25 MiB maximum, and persists extracted clauses, page numbers, source URI, and content hash in PostgreSQL. Citation validation reuses source bytes within one reasoning operation while verifying the source hash and exact cited-page text.
- Failed staged-object cleanup attempts every key and logs sanitized per-object failures. Database commit exceptions are checked against persisted claim/job/document records; objects are preserved whenever persistence is confirmed, partial, or cannot be verified.
- R2 access uses explicit endpoint, bucket, region, and credentials with bounded SDK timeouts/retries. `/readyz` checks bucket access. An empty policy prefix is reported; no policy clauses are fabricated or loaded from a local production path.

Tables are initialized with SQLAlchemy `create_all` during startup, and configured bootstrap accounts are inserted only when the username is absent. This supports a fresh pilot schema and creation of the new user table; it is not a migration system. Schema evolution for a persistent deployment requires Alembic migrations.

Document and public evaluation submissions share one in-process processing slot. A new intake request receives HTTP 503 while that slot is occupied; the slot is reserved before claim staging or evaluation download, then released after the worker finishes. This bounds active and accepted-but-pending document work to one job for the single Render process. Login throttling and SOAP tokens also remain process-local. The Render manifest pins one instance, and the container runs one worker. Restarts can interrupt document jobs (SOAP outbox submissions are recovered for reconciliation); multi-instance scaling is unsupported until durable queueing, persistent policy/job recovery, shared rate limiting, and coordinated SOAP sessions are implemented.

### Authentication and route access

- `/api/auth/login` is the only public account entry point; there is no registration API. Passwords are Argon2-hashed. Bootstrap admin and demo-officer accounts use environment values and are created only if not already present.
- Authentication uses a signed HS256 JWT in a Secure/HttpOnly/SameSite cookie in production. Sessions expire after the configured lifetime; a per-user session version invalidates sessions after password, role, or activation changes. Logout clears both cookies.
- Mutating authenticated requests require a matching CSRF cookie/header. `CORS_ALLOWED_ORIGINS` accepts only explicit origins, and production additionally requires HTTPS origins and exact trusted hosts. Response validation errors omit submitted values; unexpected errors return a generic 500 without a stack trace.
- Officer routes: claim upload/list/detail/documents, processing-job status, fraud review, adjudication, and officer-confirmed SOAP submission/reconciliation.
- Admin routes: create/list/disable demo users, view sanitized configuration, and reset user passwords. Admins do not gain claim access merely by having the admin role.
- `/health` (liveness) and `/readyz` (database and object-store readiness) are public and return no configuration values. Production disables interactive OpenAPI docs.
- When enabled, `POST /api/eval/claims` remains public by challenge contract. A response's `status_url` includes a signed per-submission status key; querying by claim ID without it returns 404. Disable `EVALUATION_API_ENABLED` when public evaluation is not required and submit synthetic data only.
- Login failures are rate-limited in memory (eight failures per client per 15 minutes). This is defense in depth for the pinned single-instance pilot, not a shared/distributed rate limiter.

`AUTH_SIGNING_KEY`, bootstrap passwords, SOAP credentials, and optional LLM credentials are never returned by the admin configuration endpoint or included in the image. The LLM is disabled by default. File size/count limits are enforced at ingestion; remote evaluation URLs retain the SSRF checks and download limits described below.

### Operational health

`/health` confirms the process responds. `/readyz` returns ready only after startup initialization, a `SELECT 1` against PostgreSQL, and an R2 bucket access check. The container and Render service use `/readyz` for health checks. FastAPI uses `debug=False`; production hides API docs and sanitizes unexpected and validation errors.

## Application components

```text
frontend/                         React + TypeScript claims/officer workbench
backend/app/
  api/routes/                     Ingestion, jobs, health, claim adjudication, eval
  core/                           Environment settings and S3-compatible object access
  db/                             SQLAlchemy models/session/initialization
  modules/
    document_ingestion/           Upload validation, storage, background jobs
    ocr_classification/           PyMuPDF/RapidOCR and text/metadata classifier
    extraction/                   Conservative source-page extraction
      completeness.py             Conservative line-item completeness guard
    fraud_detection/
      analyzer.py                 Pure deterministic signals over extracted evidence
      service.py                  Cross-claim candidate lookup and finding persistence
    adjudication/
      models.py                   Transport-independent calculation types
      engine.py                   Pure rule orchestration; no FastAPI/LLM
      policy_rules.py             Values transcribed from supplied policies
      rule_versions.py            Admission-date rule selector
      calculators/                Room, non-payable, waits, cataract, co-pay, Decimal
    policy/
      ingestion.py                PDF text/clause extraction and source provenance
      retrieval.py                Plan-filtered keyword clause retrieval
      reasoning.py                Optional structured LLM interpretation and validation
      schemas.py                  Citation, fact, and reasoning contracts
    core_system/
      soap_client.py              SOAP 1.1 transport, session token lifecycle, parsers
      service.py                   Persistent submit/reconcile/retry workflow
      schemas.py                   Officer confirmation and integration-status contracts
    evaluation_hook/
      remote_files.py             Public-IP-pinned, bounded HTTP(S) fetches
      processing.py               Queued document processing and hook result assembly
  schemas/                        Ingestion API schemas
backend/tests/                    Synthetic tests for ingestion and adjudication
scripts/                          Gold-set and M7 synthetic evaluation
docs/                             Dataset and policy-source analysis
```

SQLite and local file storage are the development defaults; production requires externally supplied PostgreSQL and S3-compatible object storage. SQLAlchemy `create_all` initializes tables. Document-page, adjudication-audit, evaluation-submission, and fraud-finding tables are additive. This project does not yet have schema migrations.

## Adjudication flow

1. The officer supplies the verified plan, core-system values, categorized bill items, exclusion/integrity assessments, and unknown network/day-care answers through `POST /api/claims/{claim_id}/adjudicate`.
2. Unambiguous admission/discharge dates, diagnosis, gross amount, and discharge-summary text may be resolved from persisted extraction/page text. The policy plan and itemized category assignments are never inferred from OCR.
3. `rule_versions.py` selects `pre_2027` for admission before 2027-01-01 and `2027` on/after that date.
4. `engine.py` validates required inputs and returns `query` with no payable amount for missing, conflicting, or explicitly review-required evidence.
5. With complete inputs, pure calculators apply named exclusions/non-payables, waiting periods, room limits/proportionate charges, cataract and annual limits, then policy/M7 co-pay. Every monetary operation uses `Decimal`.
6. The result contains a reproducible input snapshot, calculations, policy-clause citations/page references, M7 references, reason, and final decision. The audit result is stored in `adjudication_runs`.
7. The evaluation hook calls the same engine; it is disabled unless `EVALUATION_API_ENABLED=true`.
8. For officer-facing structured adjudications, the separate policy module retrieves wording only from an explicitly selected policy plan or identifier. It validates each citation against the stored clause, original PDF page, and SHA-256 file digest.
9. Optional policy reasoning receives the source clauses, extracted/verified claim facts, and deterministic rule summary. It may explain clause applicability but has no payable-amount output field and cannot change the rule result. Structured clause/fact references must resolve to supplied evidence before they are persisted in `policy_reasoning_records`.

## SOAP core integration flow

1. The sandbox root and `/core?wsdl` provide operation documentation rather than WSDL XML. It documents SOAP 1.1, namespace `http://starrhealth.example/core/v1`, `Login`, `GetPolicy`, `SubmitClaimDecision`, and `GetClaimStatus`. The adapter constructs the XML from these documented request fields and parses the documented response fields. The Login and GetClaimStatus envelope/action shape was confirmed against the live sandbox; a synthetic SubmitClaimDecision was also accepted.
2. `CoreSoapClient` keeps the session token in process memory, refreshes at the returned expiry (capped to the documented 300 seconds) or 25 authenticated calls, and logs only operation, correlation ID, outcome, and sanitized fault code. It handles `SESSION_EXPIRED` with one login refresh and retries `SYSTEM_BUSY` with bounded exponential backoff. `POLICY_NOT_FOUND` and `INVALID_REQUEST` are not automatically retried.
3. An officer action is required after an adjudication run. `POST /api/claims/{claim_id}/core-submissions` requires a `claim_adjudication` run belonging to the claim and explicit `officer_confirmed: true`; it does not submit from the recommendation alone. The request’s officer decision, amount, optional policy number, remarks, and confirmation timestamp are stored independently from `AdjudicationRun.result`.
4. Idempotency is enforced in SQL by a digest of the confirmed request and one decision submission per adjudication run. A stable generated `RequestId` is sent in `SubmitClaimDecision`; duplicate API requests reuse the existing row. Retries always reuse that RequestId, which the sandbox guarantees returns the first result.
5. A definite SOAP fault is persisted as `submission_failed`; only transient/session/configuration faults are marked retry-eligible. Network timeout, invalid submit response, or transport failure triggers a read-only `GetClaimStatus` reconciliation. Since that operation has no RequestId field, its result is displayed and the record remains `reconciliation_required`; it is not silently attributed to the pending request. An officer can reconcile again or explicitly retry the same idempotent request.
6. Integration states and sanitized core response metadata are persisted in `core_decision_submissions`, including officer vs. AI decisions, RequestId/correlation ID, attempt count, timestamps, reference/status, and errors. Startup marks interrupted `pending` submissions for reconciliation rather than replaying them.
7. The sandbox `SubmitClaimDecision` schema does not contain `PolicyNumber`; the optional policy number is preserved in the local audit but is not inserted into SOAP fields. `GetPolicy` is implemented in the client, but no unauthenticated HTTP endpoint exposes its member data.

## Challenge evaluation hook

- The public request contract is `claim_id`, `policy_number`, `files` (HTTP(S) URLs), and `network`. It persists an idempotent submission before scheduling document downloads and processing.
- URL destinations are DNS-checked and each connection is pinned to a resolved globally routable address; private addresses, nonstandard ports, credentials, redirects, oversized files, and timed-out downloads are rejected.
- Hook status polling returns `queued`, `processing`, `ready`, or `failed`, extracted required fields, deterministic decision details, the original M7 `claim_type`, and detected fraud flag names.
- Challenge policy numbers are not mapped to plans by the supplied data, so incomplete hook claims correctly remain `query`; fraud signals do not change that decision.

## Policy source and reasoning flow

1. `db.session.initialize_database` creates additive policy tables and calls `policy/ingestion.py`. The importer reads local PDFs in development or lists and fetches PDFs from the configured R2 policy prefix in production. It hashes each file, captures per-page text, splits recognized numbered clauses, and stores the source filename/reference, UIN, explicit plan name, exact clause text, heading, and page. An unchanged source is skipped on subsequent startup. Missing text, unrecognized clauses, and the absent Annexure II are recorded as source warnings rather than invented content.
2. `policy/retrieval.py` requires an explicit plan or policy identifier and ranks clauses by keyword overlap plus clause references from deterministic calculations. A shared identifier without a plan (Family/Senior UIN) and an unsupported question return no inferred policy mapping and require review. Challenge `policy_number` values are not treated as UINs.
3. Before any result is returned to the caller, `policy/reasoning.py` verifies source record metadata, fetches the referenced local/R2 PDF, and checks its hash, page, and exact stored clause text. Citation fields are populated from database records, never from model output.
4. LLM interpretation is opt-in (`POLICY_REASONING_ENABLED=false` by default) and uses a configured OpenAI-compatible chat-completions endpoint. The response must match a strict Pydantic schema; clause IDs must exist in retrieved citations, supporting fact IDs must exist in the supplied payload, and generated section/clause references must be in the retrieved set. Invalid output becomes an explicit review result.
5. Direct patient, hospital, member, and policy-number identifiers are excluded from external provider payloads. Other claim facts such as dates, diagnosis, age, and financial data may be sent when an external provider is explicitly enabled; deployments must use an approved endpoint for that information.
6. `AdjudicationRun.result` continues to hold the deterministic calculation. The separate `PolicyReasoningRecord` is linked to that run, and structured adjudication responses expose it as a separate top-level `policy_reasoning` object. The async challenge-hook status/result response is unchanged.
7. Supplied policy UINs and extraction limitations are recorded in [docs/policy-rules-analysis.md](./docs/policy-rules-analysis.md). The supplied Family and Senior sources share UIN `STHHLIP26001V06`; Annexure II is absent. M7 instructions are not policy clauses and are never cited as PDF evidence.

## Fraud analysis and review

1. Once document extraction is complete, `document_ingestion/processing.py` invokes `fraud_detection/service.py`.
2. The service loads the claim's extracted values and page text, then looks up cross-claim candidates by matching content hash, bill-number evidence, or total-billed amount.
3. The pure analyzer runs four checks: cross-claim duplicate bills, contradictory/out-of-period dates, total-vs-line-item mismatch, and patient name/age/date-of-birth inconsistencies.
4. Total comparison uses `Decimal` with paise rounding and a ₹0.01 tolerance. It is skipped unless line-item extraction is complete for the bill documents. Missing dates, ages, or names do not create findings.
5. Each persisted finding records one required flag name (`duplicate_bill`, `impossible_dates`, `total_mismatch`, or `name_age_mismatch`), severity, explanation, extracted values, confidence, and source document/page references. Evidence keys make repeat processing idempotent.
6. Claim detail responses display findings and provide an officer review endpoint/UI that records `not_fraud`, `confirmed_fraud`, or `escalated`. Findings never automatically reject a claim and never alter the adjudication result.
7. The challenge evaluation status result returns the unique detected flag names in the unchanged `fraud_flags` property.

Confidence expresses extraction/evidence strength, not the probability that fraud occurred. Hash-identical cross-claim content is strongest evidence; text/date/name comparisons inherit the minimum confidence of their cited extractions. Name comparison tolerates initials and token similarity; age differences below 3 years and DOB differences up to 31 days do not trigger a finding. The checks are intentionally conservative but remain heuristic: legitimate post-discharge billing, multiple people in a claim bundle, unusual bill layouts, OCR errors, and repeated bill references can produce ambiguous signals. Officer review is required and claim access is protected by the Phase 7 officer/admin authorization model.

## Effective-dated M7 behavior

- Legacy admissions do not receive the M7 daycare room/proportion exemption or the 15% non-network co-pay.
- 2027+ day-care classification uses the discharge summary text or same admission/discharge date.
- 2027+ daycare skips only room-rent capping and proportionate room deductions; non-payables, waiting periods, cataract sub-limits, annual available sum-insured ceiling, and existing policy co-pay remain active.
- 2027+ non-network claims add 15 percentage points to existing policy co-pay, with a combined 30% ceiling and co-pay applied after other deductions/sub-limits.
- Unknown daycare status is represented as `unknown` with a query result. Unknown M7 network status is a query; the workbench lets officers set it.

The source policy rule transcription and unresolved points are in [docs/policy-rules-analysis.md](./docs/policy-rules-analysis.md).

## Scope and trust boundaries

- The deterministic rules engine has no LLM dependency and remains the only source of payable amounts. Optional policy reasoning runs separately and cannot set payable amounts.
- OCR output is not authoritative. Missing/core facts and uncertain document flags block automatic payable values.
- Fraud findings are suspicious signals only and do not determine adjudication or fraud status.
- Annexure II was not present; day-care eligibility must be explicitly verified.
- Policy ingestion/retrieval and citations require the authorized source PDFs in the selected backend (local for development, R2 for production). Keyword retrieval and clause splitting are heuristic; the system does not perform independent legal-entailment verification of generated prose.
- Challenge `policy_number` values are not mapped to policy plans by the supplied index.
- Background processing remains in-process and does not automatically recover interrupted jobs.
- Officer authentication/authorization is implemented. Durable distributed job processing, coordinated cross-process SOAP sessions, and public deployment are not implemented. The SOAP adapter and explicit core-submission workflow are implemented for the challenge sandbox.
