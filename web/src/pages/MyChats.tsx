import { Link, Navigate } from "react-router-dom";
import { visitorApi } from "../api";
import { useBuyer } from "../buyer";
import { Header } from "../components/Site";
import { Alert, Card, PageTitle, useLoad } from "../ui";

type Chat = { company_id: string; company_name: string; conv_id: string; started_with: string; last_message: string; last_at: string };

function when(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

/** Every chat the signed-in buyer has had, across companies, newest first. */
export default function MyChats() {
  const buyer = useBuyer();
  if (!buyer) return <Navigate to="/signin?next=/chats" replace />;
  return <List token={buyer.token} />;
}

function List({ token }: { token: string }) {
  const { data, error } = useLoad(() => visitorApi(token).get<{ chats: Chat[] }>("/v1/buyers/chats"), [token]);
  return (
    <div className="blueprint min-h-screen">
      <Header />
      <main className="mx-auto w-full max-w-2xl px-5 py-10">
        <PageTitle title="My chats" hint="Pick up where you left off, or read what was said." />
        {error && <Alert>{error}</Alert>}
        {data && data.chats.length === 0 && (
          <Card>
            <p className="text-sm text-slate-600">
              No chats yet. Chats you have while signed in show up here.{" "}
              <Link to="/explore" className="underline">
                Explore homes
              </Link>
            </p>
          </Card>
        )}
        <div className="space-y-3">
          {data?.chats.map((c) => (
            <Link key={c.conv_id} to={`/c/${c.company_id}?conv=${encodeURIComponent(c.conv_id)}`} className="block">
              <Card className="transition hover:border-ink">
                <div className="flex items-baseline justify-between gap-3">
                  <p className="font-semibold">{c.company_name}</p>
                  <p className="shrink-0 text-xs text-muted">{when(c.last_at)}</p>
                </div>
                <p className="mt-1 truncate text-sm text-slate-600">{c.last_message}</p>
                <p className="mt-1 truncate text-xs text-muted">Started with: {c.started_with}</p>
              </Card>
            </Link>
          ))}
        </div>
      </main>
    </div>
  );
}
