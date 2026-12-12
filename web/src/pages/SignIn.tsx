import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { visitorApi } from "../api";
import { saveBuyer } from "../buyer";
import { Header } from "../components/Site";
import { Alert, Button, Card, Field, inputClass } from "../ui";

type Session = { token: string; buyer: { name: string; email: string } };

export default function SignIn() {
  const navigate = useNavigate();
  const asked = useSearchParams()[0].get("next") ?? "";
  // Only ever go to a page of this site.
  const next = asked.startsWith("/") && !asked.startsWith("//") && !asked.startsWith("/\\") ? asked : "/explore";
  const [creating, setCreating] = useState(true);
  const [v, setV] = useState({ name: "", phone: "", email: "", password: "" });
  const [agreed, setAgreed] = useState(false);
  const [followups, setFollowups] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (key: keyof typeof v) => (e: React.ChangeEvent<HTMLInputElement>) => setV({ ...v, [key]: e.target.value });

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = creating ? { ...v, accepted_privacy: agreed, followups } : { email: v.email, password: v.password };
      const r = await visitorApi().post<Session>(creating ? "/v1/buyers/signup" : "/v1/buyers/login", body);
      saveBuyer({ token: r.token, ...r.buyer });
      navigate(next, { replace: true });
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="blueprint min-h-screen">
      <Header />
      <main className="mx-auto w-full max-w-sm px-5 py-14">
        <Card>
          <h1 className="text-2xl font-bold">{creating ? "Create your account" : "Welcome back"}</h1>
          <p className="mt-1 text-sm text-slate-500">
            {creating ? "Free. See prices, chat with companies and book visits." : "Sign in to carry on."}
          </p>
          <form onSubmit={submit} className="mt-5 space-y-3">
            {creating && (
              <>
                <Field label="Your name">
                  <input required maxLength={80} autoComplete="name" value={v.name} onChange={set("name")} className={inputClass} />
                </Field>
                <Field label="Mobile number" hint="The company uses this if your visit changes.">
                  <input required type="tel" autoComplete="tel" value={v.phone} onChange={set("phone")} placeholder="98765 43210" className={inputClass} />
                </Field>
              </>
            )}
            <Field label="Email">
              <input required type="email" autoComplete="email" value={v.email} onChange={set("email")} className={inputClass} />
            </Field>
            <Field label="Password" hint={creating ? "At least 8 characters." : undefined}>
              <input
                required
                type="password"
                minLength={8}
                maxLength={128}
                autoComplete={creating ? "new-password" : "current-password"}
                value={v.password}
                onChange={set("password")}
                className={inputClass}
              />
            </Field>
            {creating && (
              <div className="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
                <label className="flex items-start gap-2">
                  <input required type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} className="mt-1" />
                  <span>
                    I agree to how my details are used, as explained in the{" "}
                    <Link to="/privacy" target="_blank" className="underline">
                      privacy notice
                    </Link>
                    . I can ask for them to be deleted any time.
                  </span>
                </label>
                <label className="flex items-start gap-2 text-slate-600">
                  <input type="checkbox" checked={followups} onChange={(e) => setFollowups(e.target.checked)} className="mt-1" />
                  <span>Optional: companies may message me with follow-ups about homes I looked at.</span>
                </label>
              </div>
            )}
            {error && <Alert>{error}</Alert>}
            <Button className="w-full" disabled={busy || (creating && !agreed)}>
              {busy ? "Please wait…" : creating ? "Create account" : "Sign in"}
            </Button>
          </form>
          <button
            className="mt-4 w-full text-center text-sm text-muted underline hover:text-ink"
            onClick={() => {
              setCreating(!creating);
              setError(null);
            }}
          >
            {creating ? "I already have an account" : "Create a new account"}
          </button>
        </Card>
      </main>
    </div>
  );
}
