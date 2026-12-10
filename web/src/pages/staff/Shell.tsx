import { useMemo, useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { staffApi, type StaffApi } from "../../api";
import { Alert, Button, Card } from "../../ui";

type Me = { tenant_id: string; staff_id: string; name: string };
type Session = { token: string; me: Me };
export type StaffContext = { api: StaffApi; me: Me };

const NAV = [
  ["/staff", "Approvals"],
  ["/staff/leads", "Leads"],
  ["/staff/handoffs", "Handoffs"],
  ["/staff/data", "Data"],
  ["/staff/safety", "Safety log"],
] as const;

// sessionStorage: the token is forgotten when the tab closes.
function loadSession(): Session | null {
  try {
    return JSON.parse(sessionStorage.getItem("staff") ?? "null");
  } catch {
    return null;
  }
}

export default function StaffShell() {
  const [session, setSession] = useState(loadSession);
  const api = useMemo(() => (session ? staffApi(session.token) : null), [session]);

  if (!session || !api) {
    return (
      <Login
        onDone={(s) => {
          sessionStorage.setItem("staff", JSON.stringify(s));
          setSession(s);
        }}
      />
    );
  }
  return (
    <div className="min-h-screen md:flex">
      <aside className="flex flex-col bg-slate-900 p-4 text-slate-200 md:min-h-screen md:w-56">
        <div className="mb-4">
          <p className="font-semibold text-white">Front Desk</p>
          <p className="text-xs text-slate-400">{session.me.tenant_id}</p>
        </div>
        <nav className="flex gap-1 overflow-x-auto md:flex-col">
          {NAV.map(([to, text]) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/staff"}
              className={({ isActive }) =>
                `whitespace-nowrap rounded-lg px-3 py-2 text-sm ${isActive ? "bg-indigo-600 text-white" : "hover:bg-slate-800"}`
              }
            >
              {text}
            </NavLink>
          ))}
        </nav>
        <div className="mt-4 text-xs text-slate-400 md:mt-auto">
          <p>{session.me.name}</p>
          <button
            className="mt-1 underline hover:text-white"
            onClick={() => {
              sessionStorage.removeItem("staff");
              setSession(null);
            }}
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="flex-1 p-5 md:p-8">
        <Outlet context={{ api, me: session.me } satisfies StaffContext} />
      </main>
    </div>
  );
}

function Login({ onDone }: { onDone: (s: Session) => void }) {
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function signIn() {
    setBusy(true);
    setError(null);
    try {
      const me = await staffApi(token.trim()).get<Me>("/v1/staff/me");
      onDone({ token: token.trim(), me });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <Card className="w-full max-w-sm">
        <h1 className="text-lg font-semibold">Staff sign in</h1>
        <p className="mt-1 text-sm text-slate-500">Paste the access token your admin gave you.</p>
        <form
          className="mt-4 space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            void signIn();
          }}
        >
          <input
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="Access token"
            aria-label="Access token"
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
          {error && <Alert>{error}</Alert>}
          <Button className="w-full" disabled={!token.trim() || busy}>
            {busy ? "Checking…" : "Sign in"}
          </Button>
        </form>
      </Card>
    </main>
  );
}
