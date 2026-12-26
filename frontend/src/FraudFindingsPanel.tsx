import { FormEvent, useState } from "react";

import {
  FraudFinding,
  FraudOutcome,
  reviewFraudFinding,
} from "./api";

interface FraudFindingsPanelProps {
  claimId: string;
  findings: FraudFinding[];
  documentNames: Record<string, string>;
  onUpdated: () => Promise<void>;
}

const outcomeLabels: Record<FraudOutcome, string> = {
  not_fraud: "Not fraud",
  confirmed_fraud: "Confirmed fraud",
  escalated: "Escalated",
};

function FraudFindingCard({
  claimId,
  finding,
  documentNames,
  onUpdated,
}: FraudFindingsPanelProps & { finding: FraudFinding }) {
  const [outcome, setOutcome] = useState<FraudOutcome>("not_fraud");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submitReview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await reviewFraudFinding(
        claimId,
        finding.finding_id,
        outcome,
        note.trim(),
      );
      await onUpdated();
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "Could not save fraud review",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className="rounded-xl border border-amber-200 bg-amber-50/40 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="text-sm font-semibold text-ink">
            {finding.fraud_flag.replace(/_/g, " ")}
          </h4>
          <p className="mt-1 text-xs capitalize text-muted">
            {finding.severity} severity · {Math.round(finding.confidence * 100)}%
            evidence confidence
          </p>
        </div>
        <span className="rounded-full bg-white px-2.5 py-1 text-[10px] font-semibold uppercase text-amber-800">
          {finding.review_status === "reviewed"
            ? outcomeLabels[finding.officer_outcome ?? "not_fraud"]
            : "Needs review"}
        </span>
      </div>
      <p className="mt-3 text-sm leading-6 text-slate-700">
        {finding.explanation}
      </p>
      <div className="mt-3 rounded-lg bg-white/80 p-3">
        <p className="text-[10px] font-semibold uppercase tracking-wide text-muted">
          Evidence values
        </p>
        <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words text-xs text-slate-700">
          {JSON.stringify(finding.extracted_values, null, 2)}
        </pre>
        <ul className="mt-2 space-y-1 text-xs text-muted">
          {finding.document_references.map((reference, index) => (
            <li
              key={`${reference.claim_id}-${reference.document_id}-${reference.page_number}-${index}`}
            >
              {documentNames[reference.document_id] ?? reference.document_id}
              {reference.page_number !== null
                ? ` · page ${reference.page_number}`
                : ""}
              {reference.field_name
                ? ` · ${reference.field_name.replace(/_/g, " ")}`
                : ""}
              {reference.claim_id !== claimId
                ? ` · claim ${reference.claim_id}`
                : ""}
            </li>
          ))}
        </ul>
      </div>
      {finding.review_note && (
        <p className="mt-3 text-xs text-muted">
          Officer note: {finding.review_note}
        </p>
      )}
      {finding.review_status === "pending" && (
        <form
          className="mt-4 grid gap-2 sm:grid-cols-[minmax(150px,0.6fr)_minmax(0,1fr)_auto]"
          onSubmit={submitReview}
        >
          <label className="sr-only" htmlFor={`fraud-outcome-${finding.finding_id}`}>
            Review outcome
          </label>
          <select
            id={`fraud-outcome-${finding.finding_id}`}
            className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs"
            value={outcome}
            onChange={(event) => setOutcome(event.target.value as FraudOutcome)}
            disabled={busy}
          >
            {Object.entries(outcomeLabels).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <label className="sr-only" htmlFor={`fraud-note-${finding.finding_id}`}>
            Optional officer note
          </label>
          <input
            id={`fraud-note-${finding.finding_id}`}
            className="min-w-0 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs"
            maxLength={2000}
            placeholder="Optional review note"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            disabled={busy}
          />
          <button
            type="submit"
            className="rounded-lg bg-brand px-3 py-2 text-xs font-semibold text-white disabled:opacity-50"
            disabled={busy}
          >
            {busy ? "Saving…" : "Record review"}
          </button>
          {error && (
            <p className="text-xs text-rose-700 sm:col-span-3" role="alert">
              {error}
            </p>
          )}
        </form>
      )}
    </article>
  );
}

export default function FraudFindingsPanel(props: FraudFindingsPanelProps) {
  return (
    <section className="mt-8 border-t border-slate-100 pt-6">
      <div>
        <h3 className="text-sm font-semibold">Fraud review signals</h3>
        <p className="mt-1 text-xs leading-5 text-muted">
          Deterministic checks surface suspicious evidence for officer review.
          These signals are not confirmed fraud and do not automatically reject
          a claim.
        </p>
      </div>
      {props.findings.length === 0 ? (
        <p className="mt-4 rounded-xl bg-slate-50 px-4 py-4 text-sm text-muted">
          No findings from the currently implemented checks. This is not a
          guarantee that the claim is free of fraud.
        </p>
      ) : (
        <div className="mt-4 space-y-3">
          {props.findings.map((finding) => (
            <FraudFindingCard
              {...props}
              finding={finding}
              key={finding.finding_id}
            />
          ))}
        </div>
      )}
    </section>
  );
}
