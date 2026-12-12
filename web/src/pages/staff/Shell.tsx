import { useMemo, useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import Building from "../../components/Building";
import { Logo } from "../../components/Site";
import { staffApi, type StaffApi } from "../../api";
import { Alert, Button, Card, useLoad } from "../../ui";

type Me = { tenant_id: string; staff_id: string; name: string };
type Session = { token: string; me: Me };
export type StaffContext = { api: StaffApi; me: Me };

const NAV = [
  ["/staff", "Home"],
  ["/staff/visits", "Visits"],
  ["/staff/calendar", "Calendar"],
  ["/staff/leads", "Leads"],
  ["/staff/followups", "Follow-ups"],
  ["/staff/handoffs", "Handoffs"],
  ["/staff/listings", "Listings"],
  ["/staff/data", "Uploads"],
  ["/staff/privacy", "Privacy"],
  ["/staff/company", "Company"],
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
    <div className="blueprint min-h-screen md:flex">
      <aside className="flex flex-col border-line bg-white p-4 md:sticky md:top-0 md:h-screen md:w-60 md:border-r">
        <div className="mb-4">
          <Logo />
          <CompanyName api={api} />
        </div>
        <nav className="flex gap-1 overflow-x-auto md:flex-col">
          {NAV.map(([to, text]) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/staff"}
              className={({ isActive }) =>
                `whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium transition ${isActive ? "bg-ink text-white" : "text-muted hover:bg-panel hover:text-ink"}`
              }
            >
              {text}
            </NavLink>
          ))}
        </nav>
        <div className="mt-4 text-xs text-muted md:mt-auto">
          <p>{session.me.name}</p>
          <button
            className="mt-1 underline hover:text-ink"
            onClick={() => {
              sessionStorage.removeItem("staff");
              setSession(null);
            }}
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 p-5 md:p-8">
        <Outlet context={{ api, me: session.me } satisfies StaffContext} />
      </main>
    </div>
  );
}

function CompanyName({ api }: { api: StaffApi }) {
  const { data } = useLoad(() => api.get<{ name: string }>("/v1/staff/company"), [api]);
  return <p className="mt-2 text-xs text-muted">{data?.name}</p>;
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
        <h1 className="text-2xl font-bold">Company sign in</h1>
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
      </div>
    </main>
  );
}
