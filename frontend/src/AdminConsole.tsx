import { FormEvent, useEffect, useState } from "react";

import {
  AdminConfiguration,
  SessionUser,
  createAdminUser,
  getAdminConfiguration,
  getAdminUsers,
  logout,
  updateAdminUser,
} from "./api";

interface AdminConsoleProps {
  user: SessionUser;
  onLogout: () => void;
}

const fieldClass =
  "mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm outline-none focus:border-brand focus:ring-2 focus:ring-emerald-100";

export default function AdminConsole({ user, onLogout }: AdminConsoleProps) {
  const [users, setUsers] = useState<SessionUser[]>([]);
  const [configuration, setConfiguration] = useState<AdminConfiguration | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<"officer" | "admin">("officer");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    const [latestUsers, latestConfiguration] = await Promise.all([
      getAdminUsers(),
      getAdminConfiguration(),
    ]);
    setUsers(latestUsers);
    setConfiguration(latestConfiguration);
  }

  useEffect(() => {
    let cancelled = false;
    Promise.all([getAdminUsers(), getAdminConfiguration()])
      .then(([latestUsers, latestConfiguration]) => {
        if (!cancelled) {
          setUsers(latestUsers);
          setConfiguration(latestConfiguration);
        }
      })
      .catch((loadError: unknown) => {
        if (!cancelled) {
          setError(
            loadError instanceof Error
              ? loadError.message
              : "Could not load administrator data",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleCreateUser(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await createAdminUser({ username: username.trim(), password, role });
      setUsername("");
      setPassword("");
      await refresh();
    } catch (saveError: unknown) {
      setError(saveError instanceof Error ? saveError.message : "Could not create user");
    } finally {
      setBusy(false);
    }
  }

  async function toggleUser(target: SessionUser) {
    setBusy(true);
    setError(null);
    try {
      await updateAdminUser(target.user_id, { is_active: !target.is_active });
      await refresh();
    } catch (updateError: unknown) {
      setError(updateError instanceof Error ? updateError.message : "Could not update user");
    } finally {
      setBusy(false);
    }
  }

  async function signOut() {
    setBusy(true);
    try {
      await logout();
      onLogout();
    } catch (logoutError: unknown) {
      setError(
        logoutError instanceof Error ? logoutError.message : "Could not sign out",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="min-h-screen bg-canvas px-5 py-8 text-ink sm:px-10">
      <div className="mx-auto max-w-5xl">
        <header className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-200 bg-white p-5">
          <div>
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-brand">
              Starr Health Claims Copilot
            </p>
            <h1 className="mt-2 text-2xl font-semibold">Administrator</h1>
            <p className="mt-1 text-sm text-muted">Signed in as {user.username}</p>
          </div>
          <button
            type="button"
            onClick={() => void signOut()}
            disabled={busy}
            className="rounded-lg border border-slate-200 px-4 py-2 text-sm font-semibold disabled:opacity-50"
          >
            Sign out
          </button>
        </header>

        {error && (
          <p className="mt-4 rounded-lg bg-rose-50 px-4 py-3 text-sm text-rose-700" role="alert">
            {error}
          </p>
        )}

        <section className="mt-5 rounded-2xl border border-slate-200 bg-white p-6">
          <h2 className="text-lg font-semibold">Application configuration</h2>
          {configuration ? (
            <dl className="mt-4 grid gap-4 text-sm sm:grid-cols-2 lg:grid-cols-3">
              <div><dt className="text-muted">Environment</dt><dd className="mt-1 font-medium">{configuration.app_environment}</dd></div>
              <div><dt className="text-muted">Database</dt><dd className="mt-1 font-medium">{configuration.database_backend}</dd></div>
              <div><dt className="text-muted">Evaluation hook</dt><dd className="mt-1 font-medium">{configuration.evaluation_api_enabled ? "Enabled" : "Disabled"}</dd></div>
              <div><dt className="text-muted">Policy reasoning</dt><dd className="mt-1 font-medium">{configuration.policy_reasoning_enabled ? "Enabled" : "Disabled"}</dd></div>
              <div><dt className="text-muted">LLM configured</dt><dd className="mt-1 font-medium">{configuration.llm_provider_configured ? "Yes" : "No"}</dd></div>
              <div><dt className="text-muted">SOAP configured</dt><dd className="mt-1 font-medium">{configuration.soap_configured ? "Yes" : "No"}</dd></div>
              <div><dt className="text-muted">Upload limit</dt><dd className="mt-1 font-medium">{configuration.max_upload_files} files · {Math.round(configuration.max_upload_bytes / (1024 * 1024))} MB each</dd></div>
            </dl>
          ) : (
            <p className="mt-3 text-sm text-muted">Loading configuration…</p>
          )}
          <p className="mt-4 text-xs leading-5 text-muted">
            Secrets and runtime settings are supplied by the deployment
            environment and are never displayed or edited here.
          </p>
        </section>

        <section className="mt-5 grid gap-5 lg:grid-cols-[1.2fr_0.8fr]">
          <div className="rounded-2xl border border-slate-200 bg-white p-6">
            <h2 className="text-lg font-semibold">Demo users</h2>
            <ul className="mt-4 divide-y divide-slate-100">
              {users.map((entry) => (
                <li key={entry.user_id} className="flex items-center justify-between gap-3 py-3">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">{entry.username}</p>
                    <p className="mt-1 text-xs capitalize text-muted">
                      {entry.role} · {entry.is_active ? "active" : "disabled"}
                    </p>
                  </div>
                  {entry.user_id !== user.user_id && (
                    <button
                      type="button"
                      onClick={() => void toggleUser(entry)}
                      disabled={busy}
                      className="shrink-0 rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold disabled:opacity-50"
                    >
                      {entry.is_active ? "Disable" : "Enable"}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </div>

          <form
            className="rounded-2xl border border-slate-200 bg-white p-6"
            onSubmit={handleCreateUser}
          >
            <h2 className="text-lg font-semibold">Create demo user</h2>
            <label className="mt-4 block text-sm font-medium">
              Username
              <input
                className={fieldClass}
                required
                minLength={3}
                maxLength={64}
                pattern="[A-Za-z0-9_.-]+"
                value={username}
                onChange={(event) => setUsername(event.currentTarget.value)}
                disabled={busy}
              />
            </label>
            <label className="mt-3 block text-sm font-medium">
              Temporary password
              <input
                className={fieldClass}
                type="password"
                required
                minLength={12}
                value={password}
                onChange={(event) => setPassword(event.currentTarget.value)}
                disabled={busy}
              />
            </label>
            <label className="mt-3 block text-sm font-medium">
              Role
              <select
                className={fieldClass}
                value={role}
                onChange={(event) =>
                  setRole(event.currentTarget.value === "admin" ? "admin" : "officer")
                }
                disabled={busy}
              >
                <option value="officer">Officer</option>
                <option value="admin">Admin</option>
              </select>
            </label>
            <button
              className="mt-5 rounded-lg bg-brand px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50"
              type="submit"
              disabled={busy}
            >
              Create account
            </button>
          </form>
        </section>
      </div>
    </main>
  );
}
