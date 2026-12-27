export type ProcessingStatus = "queued" | "processing" | "ready" | "failed";
export type DocumentClass =
  | "bill"
  | "discharge"
  | "prescription"
  | "ID"
  | "other";
export type PolicyPlan = "smart" | "family" | "senior";
export type LineCategory =
  | "room_rent"
  | "nursing"
  | "doctor_visit"
  | "surgeon"
  | "anaesthetist"
  | "operation_theatre"
  | "pharmacy"
  | "implants"
  | "consumables"
  | "diagnostics"
  | "cataract"
  | "other"
  | "admission_kit"
  | "toiletries"
  | "attendant_charges"
  | "documentation_charges"
  | "gloves"
  | "attendant_diet"
  | "telephone"
  | "cosmetic_charges";

export interface ClaimSummary {
  claim_id: string;
  status: ProcessingStatus;
  document_count: number;
  created_at: string;
  updated_at: string;
}

export interface ExtractedField {
  field_name: string | null;
  value: unknown | null;
  source_document_id: string | null;
  source_page: number | null;
  confidence: number | null;
  method: string | null;
}

export interface ClaimDocument {
  document_id: string;
  claim_id: string;
  original_filename: string;
  content_type: string;
  file_size: number;
  status: ProcessingStatus;
  classification: DocumentClass | null;
  classification_confidence: number | null;
  processing_attempts: number;
  error_message: string | null;
  created_at: string;
  updated_at: string;
  extractions: ExtractedField[];
}

export interface ClaimDetails extends ClaimSummary {
  documents: ClaimDocument[];
  extracted_information: Record<string, ExtractedField[]>;
  fraud_findings: FraudFinding[];
}

export type FraudFlag =
  | "duplicate_bill"
  | "impossible_dates"
  | "total_mismatch"
  | "name_age_mismatch";
export type FraudOutcome = "not_fraud" | "confirmed_fraud" | "escalated";

export interface FraudFinding {
  finding_id: string;
  fraud_flag: FraudFlag;
  severity: "low" | "medium" | "high";
  explanation: string;
  document_references: Array<{
    claim_id: string;
    document_id: string;
    page_number: number | null;
    field_name: string | null;
  }>;
  extracted_values: Record<string, unknown>;
  confidence: number;
  review_status: "pending" | "reviewed";
  officer_outcome: FraudOutcome | null;
  review_note: string | null;
  reviewed_at: string | null;
}

export interface ClaimCreated {
  claim_id: string;
  status: ProcessingStatus;
  job_id: string;
  document_ids: string[];
  status_url: string;
}

export interface JobError {
  document_id: string;
  filename: string;
  message: string;
}

export interface ProcessingJob {
  job_id: string;
  claim_id: string;
  status: ProcessingStatus;
  progress: number;
  total_documents: number;
  processed_documents: number;
  attempt_count: number;
  error_message: string | null;
  errors: JobError[];
  created_at: string;
  updated_at: string;
}

export interface AdjudicationRequest {
  policy_plan: PolicyPlan | null;
  policy_identifier?: string | null;
  policy_question?: string | null;
  admission_date: string | null;
  discharge_date: string | null;
  diagnosis: string | null;
  line_items: Array<{
    description: string;
    category: LineCategory;
    amount: string;
    cataract_related: boolean | null;
  }>;
  policy_start_date: string | null;
  continuous_coverage: boolean | null;
  continuous_coverage_start_date: string | null;
  illness_onset_date: string | null;
  is_accident: boolean | null;
  age_at_admission: number | null;
  sum_insured: string | null;
  available_sum_insured: string | null;
  room_type: "normal" | "icu" | null;
  room_days: number | null;
  cataract_eye_count: number | null;
  daycare_procedure_covered: boolean | null;
  network_status: boolean | null;
  cosmetic_treatment: boolean | null;
  self_inflicted_injury: boolean | null;
  treatment_outside_india: boolean | null;
  documents_consistent: boolean | null;
}

export interface AdjudicationCalculation {
  original_amount: string;
  deduction_amount: string;
  remaining_amount: string;
  applied_rule: string;
  policy_clause_ref: string;
  explanation: string;
}

export interface AdjudicationResult {
  claim_type: "inpatient" | "daycare" | "unknown";
  policy_version: "pre_2027" | "2027" | null;
  policy_plan: PolicyPlan | null;
  gross_amount: string | null;
  calculations: AdjudicationCalculation[];
  amount_after_deductions: string | null;
  age_copay_percent: string | null;
  network_copay_percent: string | null;
  applied_copay_percent: string | null;
  copay_amount: string | null;
  payable_amount: string | null;
  decision: "approve" | "partial" | "reject" | "query";
  reason: string;
  review_reasons: string[];
  clause_references: Array<{
    reference_id: string;
    policy_name: string;
    clause: string;
    source_page: number | null;
    source: string;
  }>;
}

export interface AdjudicationRun {
  run_id: string;
  status_url: string;
  created_at: string;
  result: AdjudicationResult;
  policy_reasoning: PolicyReasoning | null;
}

export type CoreSubmissionState =
  | "not_submitted"
  | "pending"
  | "submitted_successfully"
  | "submission_failed"
  | "reconciliation_required";
export type OfficerDecision =
  | "approve"
  | "partial"
  | "reject"
  | "query";

export interface CoreSubmissionStatus {
  claim_id: string;
  status: CoreSubmissionState;
  submission_id: string | null;
  adjudication_run_id: string | null;
  ai_recommendation: Record<string, unknown> | null;
  policy_number: string | null;
  officer_decision: OfficerDecision | null;
  officer_payable_amount: string | null;
  officer_remarks: string | null;
  officer_confirmed_at: string | null;
  request_id: string | null;
  attempt_count: number;
  retry_eligible: boolean;
  last_attempt_at: string | null;
  submitted_at: string | null;
  reconciled_at: string | null;
  core_reference_number: string | null;
  core_status: string | null;
  core_response: Record<string, unknown> | null;
  sanitized_error: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface OfficerDecisionSubmission {
  adjudication_run_id: string;
  decision: OfficerDecision;
  payable_amount: string;
  officer_confirmed: true;
  policy_number: string | null;
  remarks: string | null;
}

export interface PolicyCitation {
  clause_id: string;
  policy_name: string;
  policy_identifier: string | null;
  policy_source_id: string;
  source_filename: string;
  source_reference: string;
  source_sha256: string;
  section_number: string;
  section_heading: string | null;
  clause_number: string;
  clause_heading: string | null;
  page_number: number;
  relevant_text: string;
}

export interface PolicyFactEvidence {
  fact_id: string;
  field_name: string;
  value: unknown;
  source_document_id: string | null;
  source_page: number | null;
  confidence: number | null;
  method: string | null;
}

export interface ApplicablePolicyClause {
  citation: PolicyCitation;
  why_applies: string;
  supporting_evidence: PolicyFactEvidence[];
}

export interface PolicyReasoning {
  status:
    | "grounded"
    | "insufficient_evidence"
    | "provider_unavailable"
    | "invalid_model_output";
  explanation: string;
  applicable_clauses: ApplicablePolicyClause[];
  retrieved_clauses: PolicyCitation[];
  missing_information: string[];
  review_required: boolean;
  query_required: boolean;
  provider: string | null;
  model: string | null;
}

export interface SessionUser {
  user_id: string;
  username: string;
  role: "officer" | "admin";
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface AdminConfiguration {
  app_environment: string;
  database_backend: string;
  evaluation_api_enabled: boolean;
  policy_reasoning_enabled: boolean;
  llm_provider_configured: boolean;
  soap_configured: boolean;
  max_upload_bytes: number;
  max_upload_files: number;
  max_total_upload_bytes: number;
}

class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

function csrfToken(): string | null {
  const cookie = document.cookie
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith("starr_csrf="));
  return cookie ? decodeURIComponent(cookie.slice("starr_csrf=".length)) : null;
}

function errorMessage(payload: unknown, status: number): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }
  return `Request failed (${status})`;
}

async function readJson(response: Response): Promise<unknown> {
  const body = await response.text();
  if (!body.trim()) {
    if (!response.ok) {
      throw new ApiError(`Request failed (${response.status})`, response.status);
    }
    throw new Error(`Server returned an empty response (${response.status})`);
  }
  try {
    return JSON.parse(body) as unknown;
  } catch {
    if (!response.ok) {
      throw new ApiError(`Request failed (${response.status})`, response.status);
    }
    throw new Error(`Server returned an invalid response (${response.status})`);
  }
}

async function request<T>(url: string): Promise<T> {
  const response = await fetch(url, { credentials: "include" });
  const payload = await readJson(response);
  if (!response.ok) {
    throw new ApiError(errorMessage(payload, response.status), response.status);
  }
  return payload as T;
}

async function postJson<T>(url: string, body: unknown): Promise<T> {
  const csrf = csrfToken();
  const response = await fetch(url, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(csrf ? { "X-CSRF-Token": csrf } : {}),
    },
    body: JSON.stringify(body),
  });
  const payload = await readJson(response);
  if (!response.ok) {
    throw new ApiError(errorMessage(payload, response.status), response.status);
  }
  return payload as T;
}

export async function getCurrentUser(): Promise<SessionUser | null> {
  try {
    return await request<SessionUser>("/api/auth/me");
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

export function login(
  username: string,
  password: string,
): Promise<SessionUser> {
  return postJson<SessionUser>("/api/auth/login", { username, password });
}

export async function logout(): Promise<void> {
  const csrf = csrfToken();
  const response = await fetch("/api/auth/logout", {
    method: "POST",
    credentials: "include",
    headers: csrf ? { "X-CSRF-Token": csrf } : {},
  });
  if (!response.ok) {
    const payload = await readJson(response);
    throw new ApiError(errorMessage(payload, response.status), response.status);
  }
}

export function getAdminConfiguration(): Promise<AdminConfiguration> {
  return request<AdminConfiguration>("/api/admin/configuration");
}

export function getAdminUsers(): Promise<SessionUser[]> {
  return request<SessionUser[]>("/api/admin/users");
}

export function createAdminUser(input: {
  username: string;
  password: string;
  role: "officer" | "admin";
}): Promise<SessionUser> {
  return postJson<SessionUser>("/api/admin/users", input);
}

export async function updateAdminUser(
  userId: string,
  input: { role?: "officer" | "admin"; is_active?: boolean },
): Promise<SessionUser> {
  const csrf = csrfToken();
  const response = await fetch(`/api/admin/users/${encodeURIComponent(userId)}`, {
    method: "PATCH",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(csrf ? { "X-CSRF-Token": csrf } : {}),
    },
    body: JSON.stringify(input),
  });
  const payload = await readJson(response);
  if (!response.ok) {
    throw new ApiError(errorMessage(payload, response.status), response.status);
  }
  return payload as SessionUser;
}

export function getClaims(): Promise<ClaimSummary[]> {
  return request<ClaimSummary[]>("/api/claims");
}

export function getClaim(claimId: string): Promise<ClaimDetails> {
  return request<ClaimDetails>(`/api/claims/${encodeURIComponent(claimId)}`);
}

export function getJob(jobId: string): Promise<ProcessingJob> {
  return request<ProcessingJob>(`/api/jobs/${encodeURIComponent(jobId)}`);
}

export function retryClaimProcessing(claimId: string): Promise<ProcessingJob> {
  return postJson<ProcessingJob>(
    `/api/claims/${encodeURIComponent(claimId)}/retry-processing`,
    {},
  );
}

export function reviewFraudFinding(
  claimId: string,
  findingId: string,
  outcome: FraudOutcome,
  reviewNote: string,
): Promise<FraudFinding> {
  return postJson<FraudFinding>(
    `/api/claims/${encodeURIComponent(claimId)}/fraud-findings/${encodeURIComponent(findingId)}/review`,
    { outcome, review_note: reviewNote || null },
  );
}

export function adjudicateClaim(
  claimId: string,
  input: AdjudicationRequest,
): Promise<AdjudicationRun> {
  return postJson<AdjudicationRun>(
    `/api/claims/${encodeURIComponent(claimId)}/adjudicate`,
    input,
  );
}

export function getLatestCoreSubmission(
  claimId: string,
): Promise<CoreSubmissionStatus> {
  return request<CoreSubmissionStatus>(
    `/api/claims/${encodeURIComponent(claimId)}/core-submissions/latest`,
  );
}

export function submitCoreDecision(
  claimId: string,
  input: OfficerDecisionSubmission,
): Promise<CoreSubmissionStatus> {
  return postJson<CoreSubmissionStatus>(
    `/api/claims/${encodeURIComponent(claimId)}/core-submissions`,
    input,
  );
}

export function retryCoreSubmission(
  submissionId: string,
): Promise<CoreSubmissionStatus> {
  return postJson<CoreSubmissionStatus>(
    `/api/core-submissions/${encodeURIComponent(submissionId)}/retry`,
    {},
  );
}

export function reconcileCoreSubmission(
  submissionId: string,
): Promise<CoreSubmissionStatus> {
  return postJson<CoreSubmissionStatus>(
    `/api/core-submissions/${encodeURIComponent(submissionId)}/reconcile`,
    {},
  );
}

export function uploadClaim(
  files: File[],
  onProgress: (progress: number) => void,
): Promise<ClaimCreated> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const formData = new FormData();
    files.forEach((file) => formData.append("files", file, file.name));

    request.open("POST", "/api/claims");
    request.withCredentials = true;
    const csrf = csrfToken();
    if (csrf) request.setRequestHeader("X-CSRF-Token", csrf);
    request.responseType = "json";
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };
    request.onerror = () => reject(new Error("Network error while uploading files"));
    request.onabort = () => reject(new Error("Upload was cancelled"));
    request.onload = () => {
      const payload: unknown = request.response;
      if (request.status >= 200 && request.status < 300) {
        resolve(payload as ClaimCreated);
        return;
      }
      const message =
        typeof payload === "object" &&
        payload !== null &&
        "detail" in payload &&
        typeof payload.detail === "string"
          ? payload.detail
          : `Upload failed (${request.status})`;
      reject(new Error(message));
    };
    request.send(formData);
  });
}
