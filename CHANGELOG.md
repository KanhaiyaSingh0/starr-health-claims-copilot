# Changelog

## Unreleased

- Pin `rapidocr-onnxruntime` to the tested 1.2.3 API used to bound ONNX session threads; avoid a production `AttributeError` caused by a floating newer release.
- Reuse one lazy RapidOCR/ONNX session set, cap OCR threads, release per-page image buffers, and limit claim/evaluation processing to one admitted job per process.
- Inspect the official challenge dataset and document its inventory in `docs/dataset-inspection.md`.
- Add SQLAlchemy persistence for claims, documents, extraction results, and processing jobs.
- Add validated multi-file uploads, local storage, duplicate checks, background processing, and retry/status APIs.
- Add text/metadata document classification and source-page-aware field extraction.
- Add native PDF text extraction and local RapidOCR for images and scanned PDF pages.
- Add the React claims upload workbench with upload progress, job status, extracted fields, and document errors.
- Add deterministic Decimal calculators for policy room limits, proportionate deductions, non-payables, waiting periods, cataract caps, available sum insured, and plan co-pay.
- Add admission-date rule version selection and the 2027 day-care / non-network co-pay changes.
- Add policy-cited claim adjudication and a feature-gated evaluation API with persisted audit snapshots.
- Add an officer workbench for verified adjudication inputs, network status, calculation breakdowns, and review reasons.
- Add source-cited policy analysis and reproducible gold-set/M7 evaluation scripts.
- Apply cataract per-eye limits to the aggregate of all assessed cataract-related charges, after prior line deductions, and query when line-item attribution is incomplete.
- Require verified continuous-coverage history for specific-condition waits; a post-lapse claim uses the start date of the current uninterrupted coverage period.
- Add the exact challenge evaluation-hook request/status contract, bounded SSRF-resistant remote downloads, idempotent submissions, and asynchronous status polling while retaining structured evaluation requests.
- Add deterministic duplicate-bill, impossible-date, total-mismatch, and name/age fraud signals with source-page evidence, persistence, evaluation-hook flags, and officer review.
- Extract labeled bill number, bill date, treatment date, and patient date-of-birth fields for provenance-backed fraud checks.
- Ingest the supplied policy PDFs at startup with per-page clause text, policy metadata, source hashes, and explicit warnings for missing/unextractable evidence.
- Add policy-plan/UIN-filtered keyword clause retrieval and validate citations against the persisted clause and original PDF source page.
- Add opt-in structured policy reasoning with validated clause/fact references, a separate audit record and API response object, and workbench citations/evidence/review status.
- Keep LLM reasoning outside the deterministic calculation and leave the asynchronous challenge evaluation-hook contract unchanged.
- Add the documented Starr Core SOAP 1.1 operations, in-memory session refresh, sanitized SOAP fault handling, bounded retries, and persisted submission/reconciliation state.
- Require explicit officer confirmation tied to an adjudication run before submitting a decision; retain AI recommendation, officer-approved values, and core acknowledgement separately.
- Add RequestId-based idempotency, timeout reconciliation, eligible retry/reconcile endpoints, startup recovery of interrupted submissions, and a core status panel in the officer workbench.
- Add Argon2-password login, expiring signed HttpOnly sessions, CSRF protection, officer/admin roles, environment-only bootstrap accounts, and admin user/configuration APIs.
- Protect claim, job, adjudication, fraud-review, and SOAP routes; retain the feature-gated public evaluation hook with signed status URLs.
- Add exact-origin CORS, trusted-host checks, generic production errors, sanitized request validation, readiness checks, and secure response headers.
- Add a multi-stage production Docker image and a single-instance Render/PostgreSQL/persistent-disk Blueprint; document in-process queue limits and non-migrating schema initialization.
- Adapt the single-instance Render Blueprint for the free plan with externally supplied PostgreSQL and required production R2-compatible object storage for claim documents and policy PDFs.
- Preserve local filesystem storage for development/tests; verify policy citations against PDFs fetched from R2 and check the configured bucket in readiness.
- Verify stored claim document sizes and hashes before OCR, validate backend references at startup, recover ambiguous commits without deleting referenced objects, offload async-path S3 operations, and bound/cache policy PDF reads.
- Add officer sign-in and administrator user/configuration screens to the frontend.
- Record the public Render deployment and three-line challenge submission description; document that live OCR recovery still needs verification.
