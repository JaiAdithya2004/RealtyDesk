import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { dateTime } from "../../format";
import { Alert, Button, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Approval = {
  visit_id: number;
  lead_name: string | null;
  lead_phone: string | null;
  project: string;
  starts_at: string;
  decide_by: string | null;
};

export default function Approvals() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error, refresh } = useLoad(
    () => api.get<{ approvals: Approval[] }>("/v1/staff/approvals"),
    [api],
    15_000,
  );
  const [busy, setBusy] = useState<number | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<number, string>>({});

  async function decide(id: number, approved: boolean) {
    setBusy(id);
    setFailure(null);
    setResult(null);
    try {
      const r = await api.post<{ visit_status: string; buyer_notified_with: string }>(`/v1/staff/approvals/${id}`, {
        approved,
        note: notes[id] || null,
      });
      setResult(`Visit ${r.visit_status}. The buyer was told: “${r.buyer_notified_with}”`);
    } catch (e) {
      setFailure((e as Error).message);
    } finally {
      setBusy(null);
      await refresh();
    }
  }

  return (
    <>
      <PageTitle title="Visit approvals" hint="Nothing is booked until one of you approves it." />
      <div className="space-y-3">
        {(error || failure) && <Alert>{error ?? failure}</Alert>}
        {result && <Alert tone="green">{result}</Alert>}
        {data?.approvals.length === 0 && <Empty>No visits waiting for approval.</Empty>}
        {data?.approvals.map((a) => (
          <Card key={a.visit_id}>
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div>
                <p className="font-medium">
                  {a.lead_name ?? "Unnamed buyer"} · {a.lead_phone ?? "no phone"}
                </p>
                <p className="text-sm text-slate-600">
                  {a.project} — {dateTime(a.starts_at)}
                </p>
                <p className="text-xs text-amber-700">Decide by {dateTime(a.decide_by)}</p>
              </div>
              <div className="flex flex-wrap gap-2">
                <input
                  value={notes[a.visit_id] ?? ""}
                  onChange={(e) => setNotes({ ...notes, [a.visit_id]: e.target.value })}
                  placeholder="Note (optional)"
                  maxLength={500}
                  className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
                />
                <Button disabled={busy === a.visit_id} onClick={() => void decide(a.visit_id, true)}>
                  Approve
                </Button>
                <Button variant="danger" disabled={busy === a.visit_id} onClick={() => void decide(a.visit_id, false)}>
                  Reject
                </Button>
              </div>
            </div>
          </Card>
        ))}
      </div>
    </>
  );
}
