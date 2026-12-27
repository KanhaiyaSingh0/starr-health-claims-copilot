import { ChangeEvent, FormEvent, useEffect, useMemo, useState } from "react";

import {
  ClaimDetails,
  ClaimSummary,
  ProcessingJob,
  SessionUser,
  getClaim,
  getCurrentUser,
  getClaims,
  getJob,
  logout,
  retryClaimProcessing,
  uploadClaim,
} from "./api";
import AdjudicationPanel from "./AdjudicationPanel";
import AdminConsole from "./AdminConsole";
import FraudFindingsPanel from "./FraudFindingsPanel";
import LoginPage from "./LoginPage";

const fieldLabels: Record<string, string> = {
  patient_name: "Patient name",
  admission_date: "Admission date",
  discharge_date: "Discharge date",
  diagnosis: "Diagnosis",
  total_billed: "Total billed",
  line_items: "Line items",
  hospital_name: "Hospital name",
  patient_age: "Patient age",
  patient_dob: "Patient date of birth",
  bill_number: "Bill number",
  bill_date: "Bill date",
  treatment_date: "Treatment date",
};

function statusClasses(status: string): string {
  if (status === "ready") return "bg-emerald-50 text-emerald-700";
  if (status === "failed") return "bg-rose-50 text-rose-700";
  if (status === "processing") return "bg-amber-50 text-amber-700";
  return "bg-slate-100 text-slate-600";
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "Not found in uploaded documents";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function formatFileSize(size: number): string {
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function App() {
  const [sessionUser, setSessionUser] = useState<SessionUser | null>(null);
  const [isLoadingSession, setIsLoadingSession] = useState(true);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [claims, setClaims] = useState<ClaimSummary[]>([]);
  const [selectedClaimId, setSelectedClaimId] = useState<string | null>(null);
  const [claimDetails, setClaimDetails] = useState<ClaimDetails | null>(null);
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [activeJob, setActiveJob] = useState<ProcessingJob | null>(null);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [isUploading, setIsUploading] = useState(false);
  const [isRetrying, setIsRetrying] = useState(false);
  const [isLoadingClaims, setIsLoadingClaims] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const documentNames = useMemo(
    () =>
      Object.fromEntries(
        (claimDetails?.documents ?? []).map((document) => [
          document.document_id,
          document.original_filename,
        ]),
      ),
    [claimDetails],
  );

  useEffect(() => {
    let cancelled = false;
    getCurrentUser()
      .then((user) => {
        if (!cancelled) setSessionUser(user);
      })
      .catch((requestError: unknown) => {
        if (!cancelled) {
          setSessionError(
            requestError instanceof Error
              ? requestError.message
              : "Could not verify the current session",
          );
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoadingSession(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!sessionUser || sessionUser.role !== "officer") {
      setIsLoadingClaims(false);
      return;
    }
    setIsLoadingClaims(true);
    let cancelled = false;
    getClaims()
      .then((result) => {
        if (!cancelled) {
          setClaims(result);
          setSelectedClaimId((current) => current ?? result[0]?.claim_id ?? null);
        }
      })
      .catch((requestError: unknown) => {
        if (!cancelled) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : "Could not load claims",
          );
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoadingClaims(false);
      });
    return () => {
      cancelled = true;
    };
  }, [sessionUser]);

  useEffect(() => {
    if (!sessionUser || sessionUser.role !== "officer" || !selectedClaimId) {
      setClaimDetails(null);
      return;
    }

    let cancelled = false;
    getClaim(selectedClaimId)
      .then((result) => {
        if (!cancelled) setClaimDetails(result);
      })
      .catch((requestError: unknown) => {
        if (!cancelled) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : "Could not load claim details",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedClaimId, sessionUser]);

  useEffect(() => {
    if (!sessionUser || sessionUser.role !== "officer" || !activeJobId) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;

    const refreshJob = async () => {
      try {
        const job = await getJob(activeJobId);
        if (cancelled) return;
        setError(null);
        setActiveJob(job);

        if (job.status === "ready" || job.status === "failed") {
          const [updatedClaims, updatedDetails] = await Promise.all([
            getClaims(),
            getClaim(job.claim_id),
          ]);
          if (!cancelled) {
            setClaims(updatedClaims);
            setClaimDetails(updatedDetails);
          }
          return;
        }
        timer = setTimeout(refreshJob, 900);
      } catch (requestError) {
        if (!cancelled) {
          setError("Connection interrupted while checking processing status. Retrying…");
          timer = setTimeout(refreshJob, 3000);
        }
      }
    };

    void refreshJob();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [activeJobId, sessionUser]);

  function handleFilesChanged(event: ChangeEvent<HTMLInputElement>) {
    setSelectedFiles(Array.from(event.currentTarget.files ?? []));
    event.currentTarget.value = "";
    setError(null);
  }

  async function handleUpload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (selectedFiles.length === 0) {
      setError("Choose at least one PDF, PNG, or JPG document.");
      return;
    }

    setError(null);
    setActiveJobId(null);
    setActiveJob(null);
    setIsUploading(true);
    setUploadProgress(0);
    try {
      const created = await uploadClaim(selectedFiles, setUploadProgress);
      setUploadProgress(100);
      setSelectedFiles([]);
      setSelectedClaimId(created.claim_id);
      setActiveJobId(created.job_id);
      const updatedClaims = await getClaims();
      setClaims(updatedClaims);
    } catch (uploadError) {
      setError(
        uploadError instanceof Error ? uploadError.message : "Upload failed",
      );
    } finally {
      setIsUploading(false);
    }
  }

  async function handleRetryProcessing() {
    if (!selectedClaimId) return;
    setIsRetrying(true);
    setError(null);
    try {
      const job = await retryClaimProcessing(selectedClaimId);
      setActiveJob(job);
      setActiveJobId(job.job_id);
      const [updatedClaims, updatedDetails] = await Promise.all([
        getClaims(),
        getClaim(selectedClaimId),
      ]);
      setClaims(updatedClaims);
      setClaimDetails(updatedDetails);
    } catch (retryError) {
      setError(
        retryError instanceof Error
          ? retryError.message
          : "Could not restart claim processing",
      );
    } finally {
      setIsRetrying(false);
    }
  }

  const selectedClaim = claims.find(
    (claim) => claim.claim_id === selectedClaimId,
  );

  async function handleLogout() {
    setSessionError(null);
    try {
      await logout();
      setSessionUser(null);
      setClaims([]);
      setClaimDetails(null);
      setSelectedClaimId(null);
      setActiveJobId(null);
    } catch (logoutError: unknown) {
      setSessionError(
        logoutError instanceof Error ? logoutError.message : "Could not sign out",
      );
    }
  }

  if (isLoadingSession) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-canvas text-sm text-muted">
        Checking secure session…
      </main>
    );
  }
  if (!sessionUser) {
    return (
      <LoginPage
        initialError={sessionError}
        onAuthenticated={(user) => {
          setSessionError(null);
          setSessionUser(user);
        }}
      />
    );
  }
  if (sessionUser.role === "admin") {
    return (
      <AdminConsole
        user={sessionUser}
        onLogout={() => setSessionUser(null)}
      />
    );
  }

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <aside className="fixed inset-y-0 left-0 hidden w-64 flex-col border-r border-slate-200/80 bg-white px-5 py-7 lg:flex">
        <a href="/" className="flex items-center gap-3" aria-label="Starr home">
          <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand text-lg font-semibold text-white">
            S
          </span>
          <span className="leading-tight">
            <span className="block text-sm font-semibold tracking-tight">
              STARR HEALTH
            </span>
            <span className="mt-1 block text-xs text-muted">Claims Copilot</span>
          </span>
        </a>
        <div className="mt-14">
          <p className="px-3 text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-400">
            Workspace
          </p>
          <div className="mt-3 flex items-center gap-3 rounded-xl bg-emerald-50 px-3 py-3 text-sm font-medium text-brand">
            <span className="h-2 w-2 rounded-full bg-brand" />
            Claims
          </div>
        </div>
        <div className="mt-auto rounded-2xl border border-slate-200 bg-slate-50 p-4">
          <p className="text-xs font-semibold text-ink">Document processing</p>
          <p className="mt-1 text-xs leading-5 text-muted">
            Uploaded files use configured persistent storage and are processed
            by the document pipeline.
          </p>
        </div>
      </aside>

      <main className="min-h-screen lg:pl-64">
        <header className="flex h-[76px] items-center justify-between border-b border-slate-200/80 bg-white px-6 sm:px-10">
          <div className="flex items-center gap-3 lg:hidden">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand font-semibold text-white">
              S
            </span>
            <span className="text-sm font-semibold">Starr Health</span>
          </div>
          <p className="hidden text-sm text-muted lg:block">
            Claims operations
          </p>
          <div className="flex items-center gap-3">
            <span className="hidden text-xs text-muted sm:inline">
              {sessionUser.username}
            </span>
            <span className="rounded-full border border-slate-200 px-3 py-2 text-xs font-medium text-muted">
              {claims.length} {claims.length === 1 ? "claim" : "claims"}
            </span>
            <button
              type="button"
              onClick={() => void handleLogout()}
              className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-ink"
            >
              Sign out
            </button>
          </div>
        </header>

        <div className="mx-auto max-w-7xl px-6 py-9 sm:px-10 sm:py-11">
          <div className="mb-8">
            <p className="text-xs font-semibold uppercase tracking-[0.18em] text-brand">
              Claims workspace
            </p>
            <h1 className="mt-3 text-3xl font-semibold tracking-tight sm:text-4xl">
              Document intake
            </h1>
            <p className="mt-2 max-w-2xl text-sm leading-6 text-muted">
              Upload claim documents for classification and source-linked
              extraction. Automated results are for review and are not coverage
              decisions.
            </p>
          </div>

          <div className="grid gap-6 xl:grid-cols-[minmax(0,1.65fr)_minmax(300px,0.85fr)]">
            <section className="rounded-2xl border border-slate-200/80 bg-white p-6 shadow-panel sm:p-8">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <h2 className="text-lg font-semibold">Upload documents</h2>
                  <p className="mt-1 text-sm text-muted">
                    Add one or more PDF, PNG, or JPG files for a claim.
                  </p>
                </div>
                <span className="hidden rounded-lg bg-slate-50 px-3 py-2 text-xs text-muted sm:inline-flex">
                  Files use configured persistent storage
                </span>
              </div>

              <form className="mt-6" onSubmit={handleUpload}>
                <label
                  htmlFor="claim-files"
                  className="flex min-h-36 cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed border-slate-300 bg-slate-50/70 px-5 py-7 text-center transition hover:border-brand hover:bg-emerald-50/40"
                >
                  <span className="text-sm font-semibold text-ink">
                    Choose claim documents
                  </span>
                  <span className="mt-1 text-xs text-muted">
                    PDF, PNG, JPG · multiple files supported
                  </span>
                  <input
                    id="claim-files"
                    className="sr-only"
                    type="file"
                    accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg"
                    multiple
                    onChange={handleFilesChanged}
                    disabled={isUploading}
                  />
                </label>

                {selectedFiles.length > 0 && (
                  <ul className="mt-4 divide-y divide-slate-100 rounded-xl border border-slate-200">
                    {selectedFiles.map((file, index) => (
                      <li
                        className="flex items-center justify-between gap-4 px-4 py-3 text-sm"
                        key={`${file.name}-${file.lastModified}-${index}`}
                      >
                        <span className="min-w-0 truncate font-medium">
                          {file.name}
                        </span>
                        <span className="shrink-0 text-xs text-muted">
                          {formatFileSize(file.size)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}

                {(isUploading || activeJob) && (
                  <div className="mt-5 rounded-xl bg-slate-50 p-4">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-medium text-ink">
                        {isUploading
                          ? "Uploading files"
                          : `Processing documents · ${activeJob?.status ?? "queued"}`}
                      </span>
                      <span className="text-muted">
                        {isUploading
                          ? `${uploadProgress}%`
                          : `${activeJob?.progress ?? 0}%`}
                      </span>
                    </div>
                    <div
                      className="mt-2 h-2 overflow-hidden rounded-full bg-slate-200"
                      role="progressbar"
                      aria-label={isUploading ? "Upload progress" : "Processing progress"}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={
                        isUploading ? uploadProgress : (activeJob?.progress ?? 0)
                      }
                    >
                      <div
                        className="h-full rounded-full bg-brand transition-all"
                        style={{
                          width: `${isUploading ? uploadProgress : (activeJob?.progress ?? 0)}%`,
                        }}
                      />
                    </div>
                    {activeJob?.error_message && (
                      <p className="mt-3 text-xs text-rose-700">
                        {activeJob.error_message}
                      </p>
                    )}
                  </div>
                )}

                {error && (
                  <p
                    className="mt-4 rounded-lg bg-rose-50 px-4 py-3 text-sm text-rose-700"
                    role="alert"
                  >
                    {error}
                  </p>
                )}

                <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
                  <p className="text-xs text-muted">
                    Accepted files are validated before storage.
                  </p>
                  <button
                    type="submit"
                    disabled={isUploading || selectedFiles.length === 0}
                    className="rounded-xl bg-brand px-5 py-3 text-sm font-semibold text-white transition hover:bg-emerald-800 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {isUploading ? "Uploading…" : "Upload claim"}
                  </button>
                </div>
              </form>
            </section>

            <section className="rounded-2xl border border-slate-200/80 bg-white p-6 shadow-panel sm:p-7">
              <div className="flex items-center justify-between">
                <div>
                  <h2 className="text-lg font-semibold">Claims</h2>
                  <p className="mt-1 text-sm text-muted">Recent submissions</p>
                </div>
                {isLoadingClaims && (
                  <span className="text-xs text-muted">Loading…</span>
                )}
              </div>
              {claims.length === 0 && !isLoadingClaims ? (
                <p className="mt-6 rounded-xl bg-slate-50 px-4 py-6 text-center text-sm text-muted">
                  No claims uploaded yet.
                </p>
              ) : (
                <ul className="mt-5 space-y-2">
                  {claims.map((claim) => (
                    <li key={claim.claim_id}>
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedClaimId(claim.claim_id);
                          setError(null);
                        }}
                        className={`w-full rounded-xl border p-4 text-left transition ${
                          selectedClaimId === claim.claim_id
                            ? "border-emerald-200 bg-emerald-50/60"
                            : "border-slate-100 hover:border-slate-200 hover:bg-slate-50"
                        }`}
                      >
                        <span className="flex items-center justify-between gap-3">
                          <span className="truncate text-xs font-semibold text-ink">
                            {claim.claim_id}
                          </span>
                          <span
                            className={`rounded-full px-2 py-1 text-[10px] font-semibold uppercase ${statusClasses(claim.status)}`}
                          >
                            {claim.status}
                          </span>
                        </span>
                        <span className="mt-2 block text-xs text-muted">
                          {claim.document_count}{" "}
                          {claim.document_count === 1 ? "document" : "documents"}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>

          {selectedClaimId && (
            <section className="mt-6 rounded-2xl border border-slate-200/80 bg-white p-6 shadow-panel sm:p-8">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <p className="text-xs font-semibold uppercase tracking-[0.16em] text-brand">
                    Selected claim
                  </p>
                  <h2 className="mt-2 break-all text-lg font-semibold">
                    {selectedClaimId}
                  </h2>
                </div>
                {selectedClaim && (
                  <div className="flex items-center gap-3">
                    <span
                      className={`rounded-full px-3 py-1.5 text-xs font-semibold uppercase ${statusClasses(selectedClaim.status)}`}
                    >
                      {selectedClaim.status}
                    </span>
                    {(selectedClaim.status === "processing" ||
                      selectedClaim.status === "failed") && (
                      <button
                        type="button"
                        onClick={() => void handleRetryProcessing()}
                        disabled={isRetrying}
                        className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-ink disabled:opacity-50"
                      >
                        {isRetrying ? "Restarting…" : "Retry processing"}
                      </button>
                    )}
                  </div>
                )}
              </div>

              {!claimDetails ? (
                <p className="mt-6 text-sm text-muted">Loading claim details…</p>
              ) : (
                <>
                  <h3 className="mb-3 mt-7 text-sm font-semibold">
                    Extracted information
                  </h3>
                  <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                    {Object.entries(fieldLabels).map(([fieldName, label]) => {
                      const values =
                        claimDetails.extracted_information[fieldName] ?? [];
                      return (
                        <article
                          className="min-w-0 rounded-xl border border-slate-100 bg-slate-50/70 p-4"
                          key={fieldName}
                        >
                          <h4 className="text-xs font-semibold text-muted">
                            {label}
                          </h4>
                          {values.map((field, index) => (
                            <div
                              className="mt-2 border-t border-slate-200/70 pt-2 first:border-0 first:pt-0"
                              key={`${field.source_document_id ?? "missing"}-${field.source_page ?? 0}-${index}`}
                            >
                              <p className="break-words text-sm font-medium text-ink">
                                {formatValue(field.value)}
                              </p>
                              {field.value !== null && (
                                <p className="mt-1 break-words text-[10px] leading-4 text-muted">
                                  {documentNames[field.source_document_id ?? ""] ??
                                    field.source_document_id}
                                  {field.source_page
                                    ? ` · page ${field.source_page}`
                                    : ""}
                                  {field.confidence !== null
                                    ? ` · ${Math.round(field.confidence * 100)}%`
                                    : ""}
                                  {field.method ? ` · ${field.method}` : ""}
                                </p>
                              )}
                            </div>
                          ))}
                        </article>
                      );
                    })}
                  </div>

                  <h3 className="mb-3 mt-8 text-sm font-semibold">
                    Associated documents
                  </h3>
                  {claimDetails.documents.length === 0 ? (
                    <p className="text-sm text-muted">No documents associated.</p>
                  ) : (
                    <div className="overflow-x-auto rounded-xl border border-slate-100">
                      <table className="w-full min-w-[620px] text-left text-sm">
                        <thead className="bg-slate-50 text-xs text-muted">
                          <tr>
                            <th className="px-4 py-3 font-medium">Document</th>
                            <th className="px-4 py-3 font-medium">Class</th>
                            <th className="px-4 py-3 font-medium">Status</th>
                            <th className="px-4 py-3 font-medium">Size</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {claimDetails.documents.map((document) => (
                            <tr key={document.document_id}>
                              <td className="max-w-xs truncate px-4 py-3 font-medium">
                                {document.original_filename}
                                {document.error_message && (
                                  <span className="mt-1 block text-xs text-rose-700">
                                    {document.error_message}
                                  </span>
                                )}
                              </td>
                              <td className="px-4 py-3 capitalize text-muted">
                                {document.classification ?? "—"}
                              </td>
                              <td className="px-4 py-3">
                                <span
                                  className={`rounded-full px-2 py-1 text-[10px] font-semibold uppercase ${statusClasses(document.status)}`}
                                >
                                  {document.status}
                                </span>
                              </td>
                              <td className="px-4 py-3 text-muted">
                                {formatFileSize(document.file_size)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  <FraudFindingsPanel
                    claimId={claimDetails.claim_id}
                    findings={claimDetails.fraud_findings}
                    documentNames={documentNames}
                    onUpdated={async () => {
                      setClaimDetails(await getClaim(claimDetails.claim_id));
                    }}
                  />

                  {activeJob?.claim_id === claimDetails.claim_id &&
                    activeJob.errors.length > 0 && (
                      <div className="mt-5 rounded-xl bg-rose-50 p-4">
                        <h3 className="text-sm font-semibold text-rose-800">
                          Documents needing attention
                        </h3>
                        <ul className="mt-2 space-y-1 text-xs text-rose-700">
                          {activeJob.errors.map((jobError) => (
                            <li key={jobError.document_id}>
                              {jobError.filename}: {jobError.message}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                </>
              )}
            </section>
          )}

          {claimDetails?.status === "ready" && (
            <AdjudicationPanel key={claimDetails.claim_id} claim={claimDetails} />
          )}

          <p className="mt-8 text-center text-xs text-slate-400">
            Starr Health Claims Copilot · Deterministic rules and document review
          </p>
        </div>
      </main>
    </div>
  );
}

export default App;
