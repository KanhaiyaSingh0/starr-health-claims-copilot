import { FormEvent, useState } from "react";

import {
  AdjudicationRequest,
  AdjudicationResult,
  ClaimDetails,
  LineCategory,
  PolicyPlan,
  PolicyReasoning,
  adjudicateClaim,
} from "./api";
import CoreSubmissionPanel from "./CoreSubmissionPanel";

interface AdjudicationPanelProps {
  claim: ClaimDetails;
}

interface EditableLineItem {
  description: string;
  category: LineCategory;
  amount: string;
  cataractRelated: string;
}

const categories: Array<{ value: LineCategory; label: string }> = [
  { value: "other", label: "Other covered charge" },
  { value: "room_rent", label: "Room rent" },
  { value: "nursing", label: "Nursing" },
  { value: "doctor_visit", label: "Doctor visit" },
  { value: "surgeon", label: "Surgeon" },
  { value: "anaesthetist", label: "Anaesthetist" },
  { value: "operation_theatre", label: "Operation theatre" },
  { value: "pharmacy", label: "Pharmacy" },
  { value: "implants", label: "Implants" },
  { value: "consumables", label: "Consumables" },
  { value: "diagnostics", label: "Diagnostics" },
  { value: "cataract", label: "Cataract surgery" },
  { value: "admission_kit", label: "Admission kit (non-payable)" },
  { value: "toiletries", label: "Toiletries (non-payable)" },
  { value: "attendant_charges", label: "Attendant charges (non-payable)" },
  {
    value: "documentation_charges",
    label: "Documentation charges (non-payable)",
  },
  { value: "gloves", label: "Gloves (non-payable)" },
  { value: "attendant_diet", label: "Attendant diet (non-payable)" },
  { value: "telephone", label: "Telephone (non-payable)" },
  { value: "cosmetic_charges", label: "Cosmetic charges (non-payable)" },
];

const fieldClass =
  "mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-ink outline-none focus:border-brand focus:ring-2 focus:ring-emerald-100";

function extractedText(claim: ClaimDetails, name: string): string {
  const fields = claim.extracted_information[name] ?? [];
  const value = fields.find((field) => field.value !== null)?.value;
  return typeof value === "string" || typeof value === "number"
    ? String(value)
    : "";
}

function optionalBoolean(value: string): boolean | null {
  if (value === "true") return true;
  if (value === "false") return false;
  return null;
}

function SelectBoolean({
  label,
  value,
  onChange,
  yesLabel = "Yes",
  noLabel = "No",
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  yesLabel?: string;
  noLabel?: string;
}) {
  return (
    <label className="block text-xs font-medium text-muted">
      {label}
      <select
        className={fieldClass}
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      >
        <option value="">Needs assessment</option>
        <option value="false">{noLabel}</option>
        <option value="true">{yesLabel}</option>
      </select>
    </label>
  );
}

export default function AdjudicationPanel({ claim }: AdjudicationPanelProps) {
  const [plan, setPlan] = useState<PolicyPlan | "">("");
  const [policyIdentifier, setPolicyIdentifier] = useState("");
  const [policyQuestion, setPolicyQuestion] = useState("");
  const [network, setNetwork] = useState("");
  const [accident, setAccident] = useState("");
  const [daycareCovered, setDaycareCovered] = useState("");
  const [cosmeticTreatment, setCosmeticTreatment] = useState("");
  const [selfInflicted, setSelfInflicted] = useState("");
  const [outsideIndia, setOutsideIndia] = useState("");
  const [documentsConsistent, setDocumentsConsistent] = useState("");
  const [policyStartDate, setPolicyStartDate] = useState("");
  const [continuousCoverage, setContinuousCoverage] = useState("");
  const [continuousCoverageStartDate, setContinuousCoverageStartDate] =
    useState("");
  const [illnessOnsetDate, setIllnessOnsetDate] = useState("");
  const [age, setAge] = useState("");
  const [sumInsured, setSumInsured] = useState("");
  const [availableSumInsured, setAvailableSumInsured] = useState("");
  const [roomType, setRoomType] = useState("");
  const [roomDays, setRoomDays] = useState("");
  const [cataractEyes, setCataractEyes] = useState("");
  const [items, setItems] = useState<EditableLineItem[]>([
    { description: "", category: "other", amount: "", cataractRelated: "" },
  ]);
  const [result, setResult] = useState<AdjudicationResult | null>(null);
  const [adjudicationRunId, setAdjudicationRunId] = useState<string | null>(null);
  const [policyReasoning, setPolicyReasoning] =
    useState<PolicyReasoning | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  function updateLine(index: number, patch: Partial<EditableLineItem>) {
    setItems((current) =>
      current.map((item, itemIndex) =>
        itemIndex === index ? { ...item, ...patch } : item,
      ),
    );
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setResult(null);
    setAdjudicationRunId(null);
    setPolicyReasoning(null);
    setIsSubmitting(true);

    const lineItems = items
      .filter((item) => item.description.trim() !== "" && item.amount !== "")
      .map((item) => ({
        description: item.description.trim(),
        category: item.category,
        amount: item.amount,
        cataract_related: optionalBoolean(item.cataractRelated),
      }));
    const accidentValue = optionalBoolean(accident);
    const request: AdjudicationRequest = {
      policy_plan: plan || null,
      policy_identifier: policyIdentifier.trim() || null,
      policy_question: policyQuestion.trim() || null,
      admission_date: extractedText(claim, "admission_date") || null,
      discharge_date: extractedText(claim, "discharge_date") || null,
      diagnosis: extractedText(claim, "diagnosis") || null,
      line_items: lineItems,
      policy_start_date: policyStartDate || null,
      continuous_coverage: optionalBoolean(continuousCoverage),
      continuous_coverage_start_date:
        continuousCoverageStartDate || null,
      illness_onset_date:
        accidentValue === true ? null : illnessOnsetDate || null,
      is_accident: accidentValue,
      age_at_admission: age === "" ? null : Number(age),
      sum_insured: sumInsured || null,
      available_sum_insured: availableSumInsured || null,
      room_type: roomType === "" ? null : roomType as "normal" | "icu",
      room_days: roomDays === "" ? null : Number(roomDays),
      cataract_eye_count: cataractEyes === "" ? null : Number(cataractEyes),
      daycare_procedure_covered: optionalBoolean(daycareCovered),
      network_status: optionalBoolean(network),
      cosmetic_treatment: optionalBoolean(cosmeticTreatment),
      self_inflicted_injury: optionalBoolean(selfInflicted),
      treatment_outside_india: optionalBoolean(outsideIndia),
      documents_consistent:
        documentsConsistent === ""
          ? null
          : documentsConsistent === "consistent",
    };

    try {
      const run = await adjudicateClaim(claim.claim_id, request);
      setResult(run.result);
      setAdjudicationRunId(run.run_id);
      setPolicyReasoning(run.policy_reasoning);
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "Could not adjudicate this claim",
      );
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <section className="mt-6 rounded-2xl border border-slate-200/80 bg-white p-6 shadow-panel sm:p-8">
      <div>
        <p className="text-xs font-semibold uppercase tracking-[0.16em] text-brand">
          Deterministic rules
        </p>
        <h2 className="mt-2 text-lg font-semibold">Review adjudication inputs</h2>
        <p className="mt-1 max-w-3xl text-sm leading-6 text-muted">
          Supply verified policy/core facts and categorized bill lines. Unknown
          required facts produce a query—not a payable estimate. Set the
          hospital network status here when it is not known.
        </p>
      </div>

      <form className="mt-6 space-y-6" onSubmit={handleSubmit}>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <label className="block text-xs font-medium text-muted">
            Policy plan
            <select
              className={fieldClass}
              value={plan}
              onChange={(event) =>
                setPlan(event.currentTarget.value as PolicyPlan | "")
              }
            >
              <option value="">Select verified plan</option>
              <option value="smart">Starr Smart Health</option>
              <option value="family">Starr Family Floater</option>
              <option value="senior">Starr Senior Care</option>
            </select>
          </label>
          <label className="block text-xs font-medium text-muted">
            Policy identifier (exact UIN, when available)
            <input
              className={fieldClass}
              value={policyIdentifier}
              onChange={(event) =>
                setPolicyIdentifier(event.currentTarget.value)
              }
              maxLength={255}
              placeholder="e.g. STHHLIP26001V05"
            />
          </label>
          <label className="block text-xs font-medium text-muted">
            First policy start date
            <input
              className={fieldClass}
              type="date"
              value={policyStartDate}
              onChange={(event) => setPolicyStartDate(event.currentTarget.value)}
            />
          </label>
          <label className="block text-xs font-medium text-muted">
            Illness onset date
            <input
              className={fieldClass}
              type="date"
              value={illnessOnsetDate}
              onChange={(event) => setIllnessOnsetDate(event.currentTarget.value)}
            />
          </label>
          <SelectBoolean
            label="Continuous coverage since first policy start?"
            value={continuousCoverage}
            onChange={setContinuousCoverage}
          />
          {continuousCoverage === "false" && (
            <label className="block text-xs font-medium text-muted">
              Start of current continuous coverage
              <input
                className={fieldClass}
                type="date"
                value={continuousCoverageStartDate}
                onChange={(event) =>
                  setContinuousCoverageStartDate(event.currentTarget.value)
                }
              />
            </label>
          )}
          <SelectBoolean
            label="Accident claim?"
            value={accident}
            onChange={setAccident}
          />
          <label className="block text-xs font-medium text-muted">
            Hospital network status
            <select
              className={fieldClass}
              value={network}
              onChange={(event) => setNetwork(event.currentTarget.value)}
            >
              <option value="">Unknown — set during review</option>
              <option value="true">Network hospital</option>
              <option value="false">Non-network hospital</option>
            </select>
          </label>
          <label className="block text-xs font-medium text-muted">
            Age at admission
            <input
              className={fieldClass}
              type="number"
              min="0"
              max="125"
              value={age}
              onChange={(event) => setAge(event.currentTarget.value)}
            />
          </label>
          <label className="block text-xs font-medium text-muted">
            Sum insured
            <input
              className={fieldClass}
              inputMode="decimal"
              value={sumInsured}
              onChange={(event) => setSumInsured(event.currentTarget.value)}
            />
          </label>
          <label className="block text-xs font-medium text-muted">
            Available sum insured
            <input
              className={fieldClass}
              inputMode="decimal"
              value={availableSumInsured}
              onChange={(event) =>
                setAvailableSumInsured(event.currentTarget.value)
              }
            />
          </label>
          <SelectBoolean
            label="Day-care procedure verified in Annexure II?"
            value={daycareCovered}
            onChange={setDaycareCovered}
          />
          <label className="block text-xs font-medium text-muted">
            Room type (when room rent is billed)
            <select
              className={fieldClass}
              value={roomType}
              onChange={(event) => setRoomType(event.currentTarget.value)}
            >
              <option value="">Not supplied</option>
              <option value="normal">Normal</option>
              <option value="icu">ICU</option>
            </select>
          </label>
          <label className="block text-xs font-medium text-muted">
            Room days (when room rent is billed)
            <input
              className={fieldClass}
              type="number"
              min="1"
              value={roomDays}
              onChange={(event) => setRoomDays(event.currentTarget.value)}
            />
          </label>
          <label className="block text-xs font-medium text-muted">
            Cataract eyes (when applicable)
            <select
              className={fieldClass}
              value={cataractEyes}
              onChange={(event) => setCataractEyes(event.currentTarget.value)}
            >
              <option value="">Not supplied</option>
              <option value="1">One</option>
              <option value="2">Two</option>
            </select>
          </label>
        </div>

        <label className="block text-xs font-medium text-muted">
          Policy question (optional)
          <textarea
            className={fieldClass}
            rows={2}
            value={policyQuestion}
            onChange={(event) => setPolicyQuestion(event.currentTarget.value)}
            maxLength={1000}
            placeholder="Ask about wording relevant to this claim"
          />
        </label>

        <div>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="text-sm font-semibold">Itemized bill</h3>
              <p className="mt-1 text-xs text-muted">
                Amounts are sent as decimal strings. For cataract claims, mark
                every charge related to the surgery so the per-eye cap includes
                all charges, not just the operation fee.
              </p>
            </div>
            <button
              type="button"
              className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-ink hover:bg-slate-50"
              onClick={() =>
                setItems((current) => [
                  ...current,
                  {
                    description: "",
                    category: "other",
                    amount: "",
                    cataractRelated: "",
                  },
                ])
              }
            >
              Add bill line
            </button>
          </div>
          <div className="space-y-3">
            {items.map((item, index) => (
              <div
                className="grid gap-2 rounded-xl border border-slate-100 p-3 sm:grid-cols-[minmax(120px,1fr)_minmax(150px,1fr)_minmax(140px,1fr)_120px_auto]"
                key={index}
              >
                <label className="text-[10px] font-medium text-muted">
                  Description
                  <input
                    className={fieldClass}
                    value={item.description}
                    onChange={(event) =>
                      updateLine(index, {
                        description: event.currentTarget.value,
                      })
                    }
                    maxLength={300}
                  />
                </label>
                <label className="text-[10px] font-medium text-muted">
                  Policy category
                  <select
                    className={fieldClass}
                    value={item.category}
                    onChange={(event) =>
                      updateLine(index, {
                        category: event.currentTarget.value as LineCategory,
                      })
                    }
                  >
                    {categories.map((category) => (
                      <option key={category.value} value={category.value}>
                        {category.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="text-[10px] font-medium text-muted">
                  Amount (INR)
                  <input
                    className={fieldClass}
                    inputMode="decimal"
                    value={item.amount}
                    onChange={(event) =>
                      updateLine(index, { amount: event.currentTarget.value })
                    }
                  />
                </label>
                <label className="text-[10px] font-medium text-muted">
                  Cataract-related charge?
                  <select
                    className={fieldClass}
                    value={item.cataractRelated}
                    onChange={(event) =>
                      updateLine(index, {
                        cataractRelated: event.currentTarget.value,
                      })
                    }
                  >
                    <option value="">Not assessed</option>
                    <option value="true">Yes</option>
                    <option value="false">No</option>
                  </select>
                </label>
                {items.length > 1 && (
                  <button
                    type="button"
                    className="self-end rounded-lg px-3 py-2 text-xs text-rose-700 hover:bg-rose-50"
                    onClick={() =>
                      setItems((current) =>
                        current.filter((_, itemIndex) => itemIndex !== index),
                      )
                    }
                    aria-label={`Remove bill line ${index + 1}`}
                  >
                    Remove
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <SelectBoolean
            label="Cosmetic treatment exclusion?"
            value={cosmeticTreatment}
            onChange={setCosmeticTreatment}
          />
          <SelectBoolean
            label="Self-inflicted injury exclusion?"
            value={selfInflicted}
            onChange={setSelfInflicted}
          />
          <SelectBoolean
            label="Treatment outside India?"
            value={outsideIndia}
            onChange={setOutsideIndia}
          />
          <label className="block text-xs font-medium text-muted">
            Document integrity
            <select
              className={fieldClass}
              value={documentsConsistent}
              onChange={(event) =>
                setDocumentsConsistent(event.currentTarget.value)
              }
            >
              <option value="">Needs assessment</option>
              <option value="consistent">Consistent</option>
              <option value="suspicious">Suspicious / inconsistent</option>
            </select>
          </label>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-5">
          <p className="max-w-xl text-xs leading-5 text-muted">
            The returned result is a traceable rules calculation, not a
            substitute for required officer review.
          </p>
          <button
            type="submit"
            disabled={isSubmitting}
            className="rounded-xl bg-brand px-5 py-3 text-sm font-semibold text-white transition hover:bg-emerald-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isSubmitting ? "Calculating…" : "Run rules calculation"}
          </button>
        </div>
      </form>

      {error && (
        <p className="mt-4 rounded-lg bg-rose-50 px-4 py-3 text-sm text-rose-700" role="alert">
          {error}
        </p>
      )}

      {result && (
        <div className="mt-6 rounded-xl border border-slate-200 bg-slate-50/70 p-5">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <p className="text-xs font-semibold uppercase tracking-[0.15em] text-brand">
                {result.claim_type} · {result.policy_version ?? "version unknown"}
              </p>
              <h3 className="mt-2 text-lg font-semibold capitalize">
                {result.decision}
              </h3>
              <p className="mt-1 max-w-3xl text-sm leading-6 text-muted">
                {result.reason}
              </p>
            </div>
            <div className="rounded-xl bg-white px-4 py-3 text-right shadow-sm">
              <p className="text-xs text-muted">Payable</p>
              <p className="mt-1 text-xl font-semibold">
                {result.payable_amount === null
                  ? "Review required"
                  : `₹${result.payable_amount}`}
              </p>
            </div>
          </div>

          {result.review_reasons.length > 0 && (
            <ul className="mt-4 list-disc space-y-1 pl-5 text-sm text-amber-800">
              {result.review_reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          )}

          {result.calculations.length > 0 && (
            <div className="mt-5 overflow-x-auto rounded-lg border border-slate-200 bg-white">
              <table className="w-full min-w-[700px] text-left text-xs">
                <thead className="bg-slate-100 text-muted">
                  <tr>
                    <th className="px-3 py-2">Rule</th>
                    <th className="px-3 py-2">Original</th>
                    <th className="px-3 py-2">Deduction</th>
                    <th className="px-3 py-2">Remaining</th>
                    <th className="px-3 py-2">Clause</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {result.calculations.map((calculation, index) => (
                    <tr key={`${calculation.applied_rule}-${index}`}>
                      <td className="px-3 py-2">
                        <span className="font-medium text-ink">
                          {calculation.applied_rule}
                        </span>
                        <span className="mt-1 block text-muted">
                          {calculation.explanation}
                        </span>
                      </td>
                      <td className="px-3 py-2">₹{calculation.original_amount}</td>
                      <td className="px-3 py-2">₹{calculation.deduction_amount}</td>
                      <td className="px-3 py-2">₹{calculation.remaining_amount}</td>
                      <td className="px-3 py-2">{calculation.policy_clause_ref}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {result.clause_references.length > 0 && (
            <div className="mt-4 flex flex-wrap gap-2">
              {result.clause_references.map((reference) => (
                <span
                  className="rounded-full border border-slate-200 bg-white px-3 py-1 text-[10px] text-muted"
                  key={reference.reference_id}
                  title={`${reference.policy_name} · ${reference.source}`}
                >
                  {reference.policy_name} · {reference.clause}
                  {reference.source_page ? ` · p.${reference.source_page}` : ""}
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {policyReasoning && (
        <section className="mt-5 rounded-xl border border-slate-200 bg-white p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <p className="text-xs font-semibold uppercase tracking-[0.15em] text-brand">
                Policy evidence · {policyReasoning.status.replace(/_/g, " ")}
              </p>
              <h3 className="mt-2 text-base font-semibold">
                Evidence-grounded interpretation
              </h3>
              <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
                {policyReasoning.explanation}
              </p>
            </div>
            {(policyReasoning.review_required || policyReasoning.query_required) && (
              <span className="rounded-full bg-amber-50 px-3 py-1 text-xs font-semibold text-amber-800">
                {policyReasoning.query_required ? "Query required" : "Officer review"}
              </span>
            )}
          </div>

          {policyReasoning.missing_information.length > 0 && (
            <ul className="mt-4 list-disc space-y-1 pl-5 text-sm text-amber-800">
              {policyReasoning.missing_information.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          )}

          {policyReasoning.applicable_clauses.map(({ citation, why_applies, supporting_evidence }) => (
            <article
              className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-4"
              key={citation.clause_id}
            >
              <div className="text-xs font-semibold text-ink">
                {citation.policy_name} · §{citation.clause_number} · p.{citation.page_number}
                {citation.policy_identifier
                  ? ` · ${citation.policy_identifier}`
                  : ""}
              </div>
              <div className="mt-1 text-xs text-muted">
                {citation.source_filename} · {citation.source_reference}
                {citation.section_heading ? ` · ${citation.section_heading}` : ""}
              </div>
              <p className="mt-3 text-sm font-medium">{why_applies}</p>
              <blockquote className="mt-2 border-l-2 border-brand/40 pl-3 text-sm leading-6 text-muted">
                {citation.relevant_text}
              </blockquote>
              {supporting_evidence.length > 0 && (
                <div className="mt-3 text-xs text-muted">
                  <span className="font-semibold text-ink">Claim evidence: </span>
                  {supporting_evidence.map((fact) => (
                    <span className="mr-2" key={fact.fact_id}>
                      {fact.field_name}={String(fact.value)}
                      {fact.source_page ? ` (p.${fact.source_page})` : ""}
                    </span>
                  ))}
                </div>
              )}
              <div className="mt-2 break-all text-[10px] text-slate-400">
                Source SHA-256: {citation.source_sha256}
              </div>
            </article>
          ))}

          {policyReasoning.applicable_clauses.length === 0 &&
            policyReasoning.retrieved_clauses.length > 0 && (
              <div className="mt-4 space-y-3">
                <p className="text-xs text-muted">
                  Retrieved wording is shown for officer review; no LLM
                  interpretation is presented as grounded.
                </p>
                {policyReasoning.retrieved_clauses.map((citation) => (
                  <article
                    className="rounded-lg border border-slate-200 bg-slate-50 p-4"
                    key={citation.clause_id}
                  >
                    <div className="text-xs font-semibold text-ink">
                      {citation.policy_name} · §{citation.clause_number} · p.
                      {citation.page_number}
                      {citation.policy_identifier
                        ? ` · ${citation.policy_identifier}`
                        : ""}
                    </div>
                    <div className="mt-1 text-xs text-muted">
                      {citation.source_filename} · {citation.source_reference}
                    </div>
                    <blockquote className="mt-3 border-l-2 border-brand/40 pl-3 text-sm leading-6 text-muted">
                      {citation.relevant_text}
                    </blockquote>
                    <div className="mt-2 break-all text-[10px] text-slate-400">
                      Source SHA-256: {citation.source_sha256}
                    </div>
                  </article>
                ))}
              </div>
            )}
        </section>
      )}
      {result && adjudicationRunId && (
        <CoreSubmissionPanel
          claimId={claim.claim_id}
          adjudicationRunId={adjudicationRunId}
          recommendation={result}
        />
      )}
    </section>
  );
}
