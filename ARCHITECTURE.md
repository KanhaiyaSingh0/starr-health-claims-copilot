# Architecture

## Initial scaffold

```text
frontend/                 React + TypeScript + Vite dashboard shell
backend/
  app/
    api/routes/            HTTP route handlers
    modules/               Independent claims-domain boundaries
    main.py                FastAPI application composition
  tests/                   Backend tests
```

The frontend calls the backend health route through Vite's `/health` development proxy. The initial API exposes only `GET /health`; no claim, document, or decision endpoints are implemented.

## Intended module boundaries

- **Document ingestion:** accept and associate multiple documents with a claim.
- **OCR and classification:** identify document type and extract text without inventing source content.
- **Structured extraction:** normalize patient, admission, and bill line-item data with source traceability.
- **Policy management and retrieval:** version policy documents and return relevant, citable clauses.
- **Deterministic rules engine:** calculate coverage and deductions from validated inputs and effective-dated rules.
- **LLM policy interpretation:** explain retrieved policy text with citations; never determine the final payable amount.
- **Fraud detection:** emit review signals with supporting evidence rather than silently changing a decision.
- **Claims adjudication:** combine validated extraction, deterministic results, and review signals into a traceable decision.
- **Officer workbench APIs:** support claims review, progress, and authorized overrides.
- **SOAP core integration:** isolate session handling, retries, and idempotent exchange with the insurer's core.
- **Audit logging:** record material inputs, rule versions, decisions, citations, and human actions.
- **Evaluation:** provide a separately gated test interface and measurable evaluation outputs.

## Design decisions

- Keep transport handlers thin and place future business rules in domain modules.
- Use SQLite for local development, SQLAlchemy for database access, and a PostgreSQL driver for deployment environments.
- Keep document-derived facts distinct from inferred interpretations; preserve provenance and policy citations as first-class decision evidence.
- Treat deterministic calculations as authoritative. LLM output may assist interpretation, but cannot independently set a payable amount.
- Keep external providers configurable through environment settings; credentials must not be committed.
- Do not present mock claims, extraction results, citations, or adjudication outcomes in the initial dashboard.

## Planned claim processing flow

```text
Documents -> ingestion -> OCR/classification -> structured extraction
           -> policy retrieval -> deterministic rules -> adjudication
                                               \-> cited LLM explanation
           -> fraud signals -> officer workbench -> audited core integration
```

The flow above is a target architecture, not implemented behavior in this scaffold.
