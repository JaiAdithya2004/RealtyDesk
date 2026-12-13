import { useMemo, useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { Logo } from "../../components/Site";
import { staffApi, type StaffApi } from "../../api";
import { useLoad } from "../../ui";
import { Login, type Me, type StaffSession } from "./StaffAuth";

type Session = StaffSession;
export type StaffContext = { api: StaffApi; me: Me };

const NAV = [
  ["/staff", "Home"],
  ["/staff/visits", "Visits"],
  ["/staff/calendar", "Calendar"],
  ["/staff/integrations", "Connections"],
  ["/staff/leads", "Leads"],
  ["/staff/followups", "Follow-ups"],
  ["/staff/handoffs", "Handoffs"],
  ["/staff/listings", "Listings"],
  ["/staff/data", "Uploads"],
  ["/staff/privacy", "Privacy"],
  ["/staff/company", "Company"],
] as const;
const ADMIN_NAV = [["/staff/team", "Team"]] as const;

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
          {[...NAV, ...(session.me.role === "admin" ? ADMIN_NAV : [])].map(([to, text]) => (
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
              void api.post("/v1/staff/logout", {}).catch(() => {}); // ends the session on the server too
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
