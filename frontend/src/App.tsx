import { useEffect, useState } from "react";

type ServiceStatus = "checking" | "online" | "offline";

const statusLabel: Record<ServiceStatus, string> = {
  checking: "Checking API",
  online: "API connected",
  offline: "API unavailable",
};

function App() {
  const [serviceStatus, setServiceStatus] =
    useState<ServiceStatus>("checking");

  useEffect(() => {
    let isMounted = true;

    fetch("/health")
      .then((response) => {
        if (!response.ok) {
          throw new Error(`Health check returned ${response.status}`);
        }
        return response.json() as Promise<{ status: string }>;
      })
      .then((body) => {
        if (isMounted) {
          setServiceStatus(body.status === "ok" ? "online" : "offline");
        }
      })
      .catch(() => {
        if (isMounted) {
          setServiceStatus("offline");
        }
      });

    return () => {
      isMounted = false;
    };
  }, []);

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
            Overview
          </div>
        </div>

        <div className="mt-auto rounded-2xl border border-slate-200 bg-slate-50 p-4">
          <p className="text-xs font-semibold text-ink">Claims workspace</p>
          <p className="mt-1 text-xs leading-5 text-muted">
            Your review workspace will be available when claims services are
            connected.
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
          <div
            className="flex items-center gap-2 rounded-full border border-slate-200 px-3 py-2 text-xs font-medium text-muted"
            aria-live="polite"
          >
            <span
              className={`h-2 w-2 rounded-full ${
                serviceStatus === "online"
                  ? "bg-emerald-500"
                  : serviceStatus === "offline"
                    ? "bg-rose-500"
                    : "animate-pulse bg-amber-400"
              }`}
            />
            {statusLabel[serviceStatus]}
          </div>
        </header>

        <div className="mx-auto max-w-7xl px-6 py-10 sm:px-10 sm:py-12">
          <div className="mb-9">
            <p className="text-xs font-semibold uppercase tracking-[0.18em] text-brand">
              Claims workspace
            </p>
            <h1 className="mt-3 text-3xl font-semibold tracking-tight sm:text-4xl">
              Good day.
            </h1>
            <p className="mt-2 max-w-xl text-sm leading-6 text-muted">
              Your claims operations workspace is ready for its first
              connection.
            </p>
          </div>

          <section
            aria-label="Claims overview"
            className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4"
          >
            {["Received", "In review", "Awaiting information", "Completed"].map(
              (label) => (
                <article
                  key={label}
                  className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-panel"
                >
                  <p className="text-sm font-medium text-muted">{label}</p>
                  <p className="mt-5 text-3xl font-semibold text-slate-300">—</p>
                  <p className="mt-2 text-xs text-slate-400">
                    No claims data connected
                  </p>
                </article>
              ),
            )}
          </section>

          <section className="mt-6 rounded-2xl border border-slate-200/80 bg-white p-8 shadow-panel sm:p-12">
            <div className="mx-auto max-w-lg text-center">
              <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-emerald-50 text-brand">
                <svg
                  aria-hidden="true"
                  width="24"
                  height="24"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.7"
                >
                  <path d="M4 7.5A2.5 2.5 0 0 1 6.5 5H20v14H6.5A2.5 2.5 0 0 1 4 16.5z" />
                  <path d="M4 8h13M8 12h8M8 15h5" />
                </svg>
              </div>
              <h2 className="mt-5 text-lg font-semibold">No claims to review</h2>
              <p className="mt-2 text-sm leading-6 text-muted">
                Claims and review metrics will appear here once the claims
                services are implemented and connected. No sample or simulated
                claim data is shown.
              </p>
            </div>
          </section>

          <p className="mt-8 text-center text-xs text-slate-400">
            Starr Health Claims Copilot · Initial scaffold
          </p>
        </div>
      </main>
    </div>
  );
}

export default App;
