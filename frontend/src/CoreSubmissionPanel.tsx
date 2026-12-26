import { FormEvent, useEffect, useState } from "react";

import {
  AdjudicationResult,
  CoreSubmissionStatus,
  OfficerDecision,
  getLatestCoreSubmission,
  reconcileCoreSubmission,
  retryCoreSubmission,
  submitCoreDecision,
} from "./api";

interface CoreSubmissionPanelProps {
  claimId: string;
  adjudicationRunId: string;
  recommendation: AdjudicationResult;
}

const stateLabels: Record<CoreSubmissionStatus["status"], string> = {
  not_submitted: "Not submitted",
  pending: "Submission pending",
  submitted_successfully: "Submitted successfully",
  submission_failed: "Submission failed",
  reconciliation_required: "Reconciliation required",
};

function isOfficerDecision(value: string): value is OfficerDecision {
  return ["approve", "partial", "reject", "query"].includes(value);
}

const fieldClass =
  "mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-ink outline-none focus:border-brand focus:ring-2 focus:ring-emerald-100";

export default function CoreSubmissionPanel({
  claimId,
  adjudicationRunId,
  recommendation,
}: CoreSubmissionPanelProps) {
  const [submission, setSubmission] = useState<CoreSubmissionStatus | null>(null);
  const [decision, setDecision] = useState<OfficerDecision | "">("");
  const [payableAmount, setPayableAmount] = useState("");
  const [policyNumber, setPolicyNumber] = useState("");
  const [remarks, setRemarks] = useState("");
  const [officerConfirmed, setOfficerConfirmed] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getLatestCoreSubmission(claimId)
      .then((result) => {
        if (!cancelled) setSubmission(result);
      })
      .catch((requestError: unknown) => {
        if (!cancelled) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : "Could not retrieve core submission status",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [claimId]);

  useEffect(() => {
    if (!submission || submission.status !== "pending") return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;

    const poll = async () => {
      try {
        const latest = await getLatestCoreSubmission(claimId);
        if (cancelled) return;
        setSubmission(latest);
        if (latest.status === "pending") {
          timer = setTimeout(poll, 1200);
        }
      } catch (requestError) {
        if (!cancelled) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : "Could not retrieve core submission status",
          );
          timer = setTimeout(poll, 2500);
        }
      }
    };
    timer = setTimeout(poll, 1200);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [claimId, submission?.submission_id, submission?.status]);

  const isNewAdjudication =
    submission?.status === "submitted_successfully" &&
    submission.adjudication_run_id !== adjudicationRunId;
  const canSubmit =
    submission?.status === "not_submitted" || isNewAdjudication;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!decision || !officerConfirmed) return;
    setIsBusy(true);
    setError(null);
    try {
      const response = await submitCoreDecision(claimId, {
        adjudication_run_id: adjudicationRunId,
        decision,
        payable_amount: payableAmount,
        officer_confirmed: true,
        policy_number: policyNumber.trim() || null,
        remarks: remarks.trim() || null,
      });
      setSubmission(response);
      setOfficerConfirmed(false);
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "Could not submit the officer-confirmed decision",
      );
    } finally {
      setIsBusy(false);
    }
  }

  async function runAction(
    action: (submissionId: string) => Promise<CoreSubmissionStatus>,
  ) {
    if (!submission?.submission_id) return;
    setIsBusy(true);
    setError(null);
    try {
      setSubmission(await action(submission.submission_id));
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "Could not update the core submission",
      );
    } finally {
      setIsBusy(false);
    }
  }

  return (
    <section className="mt-5 rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.15em] text-brand">
            Core-system integration
          </p>
          <h3 className="mt-2 text-base font-semibold">
            Officer decision and core acknowledgement
          </h3>
          <p className="mt-1 max-w-3xl text-sm leading-6 text-muted">
            The recommendation is not submitted automatically. Confirm an
            officer decision and payable amount to create a separately audited
            core submission.
          </p>
        </div>
        <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-700">
          {submission ? stateLabels[submission.status] : "Loading core status"}
        </span>
      </div>

      <div className="mt-4 grid gap-3 rounded-lg bg-slate-50 p-4 text-sm sm:grid-cols-2">
        <p>
          <span className="text-muted">AI recommendation: </span>
          <strong className="capitalize">{recommendation.decision}</strong>
        </p>
        <p>
          <span className="text-muted">AI payable: </span>
          <strong>
            {recommendation.payable_amount === null
              ? "Requires review"
              : `₹${recommendation.payable_amount}`}
          </strong>
        </p>
        {submission?.submission_id && (
          <>
            <p>
              <span className="text-muted">Officer decision: </span>
              <strong className="capitalize">
                {submission.officer_decision} · ₹
                {submission.officer_payable_amount}
              </strong>
            </p>
            <p>
              <span className="text-muted">Core status: </span>
              <strong>{submission.core_status ?? stateLabels[submission.status]}</strong>
            </p>
            {submission.core_reference_number && (
              <p>
                <span className="text-muted">Core reference: </span>
                <strong>{submission.core_reference_number}</strong>
              </p>
            )}
            <p>
              <span className="text-muted">Attempts: </span>
              <strong>{submission.attempt_count}</strong>
            </p>
          </>
        )}
      </div>

      {submission?.sanitized_error && (
        <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">
          {submission.sanitized_error}
        </p>
      )}
      {submission?.core_response && (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs font-semibold text-muted">
            Core-system response
          </summary>
          <pre className="mt-2 overflow-x-auto whitespace-pre-wrap rounded-lg bg-slate-50 p-3 text-xs">
            {JSON.stringify(submission.core_response, null, 2)}
          </pre>
        </details>
      )}

      {canSubmit && (
        <form className="mt-4 space-y-3 border-t border-slate-100 pt-4" onSubmit={handleSubmit}>
          <p className="text-xs font-semibold text-ink">
            Officer-approved values — compare with the AI recommendation above
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block text-xs font-medium text-muted">
              Final decision
              <select
                className={fieldClass}
                required
                value={decision}
                onChange={(event) => {
                  const selected = event.currentTarget.value;
                  setDecision(isOfficerDecision(selected) ? selected : "");
                }}
                disabled={isBusy}
              >
                <option value="">Select officer decision</option>
                <option value="approve">Approve</option>
                <option value="partial">Partial</option>
                <option value="reject">Reject</option>
                <option value="query">Query</option>
              </select>
            </label>
            <label className="block text-xs font-medium text-muted">
              Officer-approved payable amount (INR)
              <input
                className={fieldClass}
                inputMode="decimal"
                type="number"
                min="0"
                step="0.01"
                required
                value={payableAmount}
                onChange={(event) =>
                  setPayableAmount(event.currentTarget.value)
                }
                disabled={isBusy}
              />
            </label>
            <label className="block text-xs font-medium text-muted">
              Policy number (audit only; not in SubmitClaimDecision SOAP fields)
              <input
                className={fieldClass}
                maxLength={255}
                value={policyNumber}
                onChange={(event) => setPolicyNumber(event.currentTarget.value)}
                disabled={isBusy}
              />
            </label>
            <label className="block text-xs font-medium text-muted">
              Decision remarks
              <input
                className={fieldClass}
                maxLength={2000}
                value={remarks}
                onChange={(event) => setRemarks(event.currentTarget.value)}
                disabled={isBusy}
              />
            </label>
          </div>
          <label className="flex items-start gap-2 text-xs leading-5 text-muted">
            <input
              type="checkbox"
              className="mt-1"
              required
              checked={officerConfirmed}
              onChange={(event) =>
                setOfficerConfirmed(event.currentTarget.checked)
              }
              disabled={isBusy}
            />
            I confirm this is the officer-approved final decision and authorize
            its submission to the configured core sandbox.
          </label>
          <button
            type="submit"
            disabled={isBusy || !officerConfirmed}
            className="rounded-lg bg-brand px-4 py-2.5 text-xs font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isBusy ? "Submitting…" : "Confirm officer decision & submit"}
          </button>
        </form>
      )}

      {submission?.status === "reconciliation_required" &&
        submission.submission_id && (
          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-semibold text-ink disabled:opacity-50"
              onClick={() =>
                void runAction(reconcileCoreSubmission)
              }
              disabled={isBusy}
            >
              Reconcile core status
            </button>
            <button
              type="button"
              className="rounded-lg border border-amber-300 px-3 py-2 text-xs font-semibold text-amber-900 disabled:opacity-50"
              onClick={() => void runAction(retryCoreSubmission)}
              disabled={isBusy}
              title="Resubmits with the same core RequestId after a status check."
            >
              Retry same idempotent request
            </button>
          </div>
        )}
      {submission?.status === "submission_failed" &&
        submission.submission_id &&
        submission.retry_eligible && (
          <button
            type="button"
            className="mt-4 rounded-lg border border-amber-300 px-3 py-2 text-xs font-semibold text-amber-900 disabled:opacity-50"
            onClick={() => void runAction(retryCoreSubmission)}
            disabled={isBusy}
          >
            Retry eligible submission
          </button>
        )}
      {error && (
        <p className="mt-3 text-xs text-rose-700" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
