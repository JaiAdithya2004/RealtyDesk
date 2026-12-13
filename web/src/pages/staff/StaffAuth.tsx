import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import Building from "../../components/Building";
import { Logo } from "../../components/Site";
import { staffApi } from "../../api";
import { Alert, Button, Card, Field, inputClass } from "../../ui";

export type Me = { tenant_id: string; staff_id: string; name: string; role?: string };
export type StaffSession = { token: string; me: Me };

/** Left picture, right card. Shared by every staff sign-in screen. */
export function AuthFrame({ children }: { children: React.ReactNode }) {
  return (
    <main className="blueprint grid min-h-screen lg:grid-cols-2">
      <div className="hidden flex-col justify-between border-r border-line p-10 lg:flex">
        <Logo />
        <Building className="mx-auto w-full max-w-md" />
        <p className="max-w-sm text-muted">See who is visiting, read lead briefs and keep your listings current.</p>
      </div>
      <div className="flex items-center justify-center p-6">
        <Card className="w-full max-w-sm">
          <div className="mb-5 lg:hidden">
            <Logo />
          </div>
          {children}
        </Card>
      </div>
    </main>
  );
}

type Mode = "password" | "forgot" | "token";

export function Login({ onDone }: { onDone: (s: StaffSession) => void }) {
  const [mode, setMode] = useState<Mode>("password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(job: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      await job();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      if (mode === "password") {
        onDone(await staffApi("").post<StaffSession>("/v1/staff/login", { email, password }));
      } else if (mode === "forgot") {
        const r = await staffApi("").post<{ message: string }>("/v1/staff/forgot", { email });
        setNote(r.message);
      } else {
        const t = token.trim();
        onDone({ token: t, me: await staffApi(t).get<Me>("/v1/staff/me") });
      }
    });
  };

  const title = mode === "forgot" ? "Reset your password" : "Company sign in";
  const lead =
    mode === "forgot"
      ? "Enter your work email. If it has a login, we send a link to choose a new password."
      : mode === "token"
        ? "Paste the access token your admin gave you."
        : "Sign in with the email your company invited.";

  return (
    <AuthFrame>
      <h1 className="text-2xl font-bold">{title}</h1>
      <p className="mt-1 text-sm text-slate-500">{lead}</p>
      <form className="mt-4 space-y-3" onSubmit={submit}>
        {mode !== "token" && (
          <Field label="Email">
            <input type="email" required autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} className={inputClass} />
          </Field>
        )}
        {mode === "password" && (
          <Field label="Password">
            <input type="password" required autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className={inputClass} />
          </Field>
        )}
        {mode === "token" && (
          <input
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="Access token"
            aria-label="Access token"
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
        )}
        {error && <Alert>{error}</Alert>}
        {note && <Alert tone="green">{note}</Alert>}
        <Button className="w-full" disabled={busy || (mode === "token" && !token.trim())}>
          {busy ? "Please wait…" : mode === "forgot" ? "Send reset link" : "Sign in"}
        </Button>
      </form>
      <div className="mt-4 flex flex-col gap-1 text-center text-sm text-muted">
        {mode === "password" && (
          <button className="underline hover:text-ink" onClick={() => setMode("forgot")}>
            Forgot password?
          </button>
        )}
        {mode !== "password" && (
          <button className="underline hover:text-ink" onClick={() => setMode("password")}>
            Back to sign in
          </button>
        )}
        {mode !== "token" && (
          <button className="underline hover:text-ink" onClick={() => setMode("token")}>
            Use an access token instead
          </button>
        )}
      </div>
    </AuthFrame>
  );
}

/** Opened from an email link: choose a password (invitation or reset), then go straight in. */
export function ChoosePassword({ kind }: { kind: "accept" | "reset" }) {
  const token = useSearchParams()[0].get("token") ?? "";
  const navigate = useNavigate();
  const [pw, setPw] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const mismatch = again !== "" && pw !== again;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const s = await staffApi("").post<StaffSession>(`/v1/staff/${kind}`, { token, password: pw });
      sessionStorage.setItem("staff", JSON.stringify(s));
      navigate("/staff", { replace: true });
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <AuthFrame>
      <h1 className="text-2xl font-bold">{kind === "accept" ? "Welcome. Choose a password" : "Choose a new password"}</h1>
      <p className="mt-1 text-sm text-slate-500">At least 10 characters. You will be signed in right after.</p>
      <form className="mt-4 space-y-3" onSubmit={submit}>
        <Field label="New password">
          <input type="password" required minLength={10} maxLength={128} autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} className={inputClass} />
        </Field>
        <Field label="Type it again">
          <input type="password" required autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} className={inputClass} />
        </Field>
        {mismatch && <Alert>The two passwords are different.</Alert>}
        {error && <Alert>{error}</Alert>}
        <Button className="w-full" disabled={busy || !token || pw.length < 10 || pw !== again}>
          {busy ? "Please wait…" : "Save and sign in"}
        </Button>
      </form>
      <p className="mt-4 text-center text-sm text-muted">
        <Link to="/staff" className="underline hover:text-ink">
          Back to sign in
        </Link>
      </p>
    </AuthFrame>
  );
}
