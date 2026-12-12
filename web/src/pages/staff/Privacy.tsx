import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { dateTime, label } from "../../format";
import { Alert, Badge, Button, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Row = {
  id: number;
  requested_by: "buyer" | "staff" | "agent";
  requested_at: string;
  due_at: string;
  days_left: number | null;
  lead: { id: number; name: string | null } | null;
  completed_at: string | null;
  completed_by: string | null;
  removed: Record<string, number>;
};
type Data = { days: number; pending: Row[]; done: Row[] };

export default function Privacy() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error, refresh } = useLoad(() => api.get<Data>("/v1/staff/privacy"), [api], 60_000);
  const [problem, setProblem] = useState<string | null>(null);

  async function erase(r: Row) {
    const who = r.lead?.name ?? "this buyer";
    if (!confirm(`Erase ${who}'s data now? Their chat, details, visits and notes are deleted for good. This cannot be undone.`)) return;
    setProblem(null);
    try {
      await api.post(`/v1/staff/privacy/${r.id}/erase`, {});
    } catch (e) {
      setProblem((e as Error).message);
    }
    await refresh();
  }

  return (
    <>
      <PageTitle
        title="Privacy requests"
        hint={`When a buyer asks us to delete their data, it must be gone within ${data?.days ?? 30} days. You can erase earlier. Anything still waiting on its due date is erased automatically.`}
      />
      {(error || problem) && <Alert>{error ?? problem}</Alert>}
      <h2 className="mb-2 font-bold">Waiting</h2>
      {data?.pending.length === 0 && <Empty>No deletion requests are waiting.</Empty>}
      <ul className="space-y-2">
        {data?.pending.map((r) => (
          <li key={r.id}>
            <Card className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="font-medium">{r.lead?.name ?? "A buyer who never gave a name"}</p>
                <p className="text-sm text-slate-500">
                  Asked {dateTime(r.requested_at)} ({label(r.requested_by)}) · due {dateTime(r.due_at)}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <Badge tone={(r.days_left ?? 0) <= 7 ? "rose" : "amber"}>{r.days_left} days left</Badge>
                <Button variant="danger" onClick={() => void erase(r)}>
                  Erase now
                </Button>
              </div>
            </Card>
          </li>
        ))}
      </ul>
      <h2 className="mb-2 mt-8 font-bold">Done in the last 90 days</h2>
      {data?.done.length === 0 && <Empty>Nothing yet.</Empty>}
      <ul className="space-y-2">
        {data?.done.map((r) => (
          <li key={r.id} className="rounded-lg border border-line bg-white px-4 py-3 text-sm">
            Erased {dateTime(r.completed_at)} by {r.completed_by === "system" ? "the automatic check" : r.completed_by}.{" "}
            <span className="text-slate-500">
              Removed: {Object.entries(r.removed).map(([k, n]) => `${n} ${label(k)}`).join(", ") || "nothing left"}.
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-6 text-xs text-slate-500">
        Files you already downloaded from Leads are not changed. Delete the rows for these buyers there yourself.
      </p>
    </>
  );
}
