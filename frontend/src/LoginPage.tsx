import { FormEvent, useState } from "react";

import { SessionUser, login } from "./api";

interface LoginPageProps {
  onAuthenticated: (user: SessionUser) => void;
  initialError?: string | null;
}

export default function LoginPage({
  onAuthenticated,
  initialError,
}: LoginPageProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(initialError ?? null);
  const [busy, setBusy] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onAuthenticated(await login(username.trim(), password));
      setPassword("");
    } catch (loginError: unknown) {
      setError(
        loginError instanceof Error
          ? loginError.message
          : "Sign in failed",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-5 py-10 text-ink">
      <section className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-7 shadow-panel sm:p-9">
        <div className="flex items-center gap-3">
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-brand text-lg font-semibold text-white">
            S
          </span>
          <div>
            <p className="text-sm font-semibold tracking-tight">STARR HEALTH</p>
            <p className="mt-1 text-xs text-muted">Claims Copilot</p>
          </div>
        </div>
        <h1 className="mt-8 text-2xl font-semibold tracking-tight">
          Officer sign in
        </h1>
        <p className="mt-2 text-sm leading-6 text-muted">
          Sign in with the demo or officer account provided by the deployment
          administrator.
        </p>
        <form className="mt-6 space-y-4" onSubmit={handleSubmit}>
          <label className="block text-sm font-medium">
            Username
            <input
              className="mt-1.5 w-full rounded-lg border border-slate-200 px-3 py-2.5 text-sm outline-none focus:border-brand focus:ring-2 focus:ring-emerald-100"
              autoComplete="username"
              required
              minLength={3}
              maxLength={64}
              value={username}
              onChange={(event) => setUsername(event.currentTarget.value)}
              disabled={busy}
            />
          </label>
          <label className="block text-sm font-medium">
            Password
            <input
              className="mt-1.5 w-full rounded-lg border border-slate-200 px-3 py-2.5 text-sm outline-none focus:border-brand focus:ring-2 focus:ring-emerald-100"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.currentTarget.value)}
              disabled={busy}
            />
          </label>
          {error && (
            <p className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700" role="alert">
              {error}
            </p>
          )}
          <button
            className="w-full rounded-lg bg-brand px-4 py-3 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
            type="submit"
            disabled={busy}
          >
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
        <p className="mt-5 text-xs leading-5 text-muted">
          Accounts are provisioned by an administrator. Public registration is
          disabled.
        </p>
      </section>
    </main>
  );
}
