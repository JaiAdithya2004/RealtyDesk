import { useState } from "react";
import { useOutletContext, useSearchParams } from "react-router-dom";
import { Alert, Button, Card, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Kind = "gmail" | "calendar";
type Item = { label: string; available: boolean; status: "not_connected" | "pending" | "active"; connected_at: string | null };
type Overview = { integrations: Record<Kind, Item>; can_change: boolean };

const WHAT: Record<Kind, string> = {
  gmail: "Alerts to your team, visit reminders and follow-ups are sent from your own Gmail instead of ours.",
  calendar: "Every confirmed visit is added to your own Google Calendar, and removed if the buyer cancels.",
};

export default function Connections() {
  const { api } = useOutletContext<StaffContext>();
  const [params] = useSearchParams();
  const [tick, setTick] = useState(0);
  const { data, error } = useLoad(() => api.get<Overview>("/v1/staff/integrations"), [api, tick]);
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ tone: "rose" | "green"; text: string } | null>(
    params.get("connected") ? { tone: "green", text: "Welcome back. Checking your connection..." } : null,
  );

  async function act(key: string, job: () => Promise<string | void>) {
    setBusy(key);
    setMsg(null);
    try {
      const text = await job();
      if (text) setMsg({ tone: "green", text });
      setTick((t) => t + 1);
    } catch (e) {
      setMsg({ tone: "rose", text: (e as Error).message });
    } finally {
      setBusy(null);
    }
  }

  const connect = (kind: Kind) =>
    act(kind, async () => {
      const r = await api.post<{ url: string }>(`/v1/staff/integrations/${kind}/connect`, {});
      window.location.href = r.url; // Composio's page, then Google's sign-in, then back here
    });

  const disconnect = (kind: Kind) =>
    act(kind, async () => {
      await api.post(`/v1/staff/integrations/${kind}/disconnect`, {});
      return "Disconnected.";
    });

  const syncNow = () =>
    act("sync", async () => {
      const r = await api.post<{ added: number; removed: number }>("/v1/staff/integrations/calendar/sync", {});
      return `Calendar updated: ${r.added} added, ${r.removed} removed.`;
    });

  return (
    <>
      <PageTitle title="Connections" hint="Link your own Gmail and Google Calendar. You sign in with Google on the next page; we never see your password." />
      {error && <Alert>{error}</Alert>}
      {msg && <Alert tone={msg.tone}>{msg.text}</Alert>}
      {data && !data.can_change && <Alert>Only a company administrator can change connections.</Alert>}
      <div className="space-y-3">
        {data &&
          (["gmail", "calendar"] as Kind[]).map((kind) => {
            const it = data.integrations[kind];
            return (
              <Card key={kind} className="flex flex-wrap items-center justify-between gap-3">
                <div className="max-w-xl">
                  <p className="font-semibold">
                    {it.label}{" "}
                    <span className="text-xs font-normal text-muted">
                      {it.status === "active" ? "· connected" : it.status === "pending" ? "· waiting for you to finish signing in" : "· not connected"}
                    </span>
                  </p>
                  <p className="mt-1 text-sm text-muted">{WHAT[kind]}</p>
                  {!it.available && <p className="mt-1 text-sm text-muted">Not switched on for this server yet.</p>}
                </div>
                {data.can_change && it.available && (
                  <div className="flex gap-2">
                    {kind === "calendar" && it.status === "active" && (
                      <Button disabled={busy !== null} onClick={() => void syncNow()}>
                        Update now
                      </Button>
                    )}
                    <Button disabled={busy !== null} onClick={() => void connect(kind)}>
                      {it.status === "active" ? "Reconnect" : "Connect"}
                    </Button>
                    {it.status !== "not_connected" && (
                      <Button disabled={busy !== null} onClick={() => void disconnect(kind)}>
                        Disconnect
                      </Button>
                    )}
                  </div>
                )}
              </Card>
            );
          })}
      </div>
    </>
  );
}
