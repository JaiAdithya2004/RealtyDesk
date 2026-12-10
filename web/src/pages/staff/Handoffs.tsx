import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { dateTime, label } from "../../format";
import { Alert, Badge, Button, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Handoff = { id: number; lead_id: number | null; reason: string; summary: string | null; created_at: string };

export default function Handoffs() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error, refresh } = useLoad(
    () => api.get<{ handoffs: Handoff[] }>("/v1/staff/handoffs?status=open"),
    [api],
    20_000,
  );
  const [failure, setFailure] = useState<string | null>(null);

  async function resolve(id: number) {
    try {
      await api.post(`/v1/staff/handoffs/${id}/resolve`, {});
      setFailure(null);
    } catch (e) {
      setFailure((e as Error).message);
    }
    await refresh();
  }

  return (
    <>
      <PageTitle title="Handoffs" hint="Conversations the assistant passed to a person." />
      <div className="space-y-3">
        {(error || failure) && <Alert>{error ?? failure}</Alert>}
        {data?.handoffs.length === 0 && <Empty>Nothing needs a person right now.</Empty>}
        {data?.handoffs.map((h) => (
          <Card key={h.id} className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <Badge tone="rose">{label(h.reason)}</Badge>
              <p className="mt-2 text-sm">{h.summary ?? "No summary."}</p>
              <p className="text-xs text-slate-500">
                {dateTime(h.created_at)}
                {h.lead_id ? ` · lead #${h.lead_id}` : ""}
              </p>
            </div>
            <Button variant="ghost" onClick={() => void resolve(h.id)}>
              Mark resolved
            </Button>
          </Card>
        ))}
      </div>
    </>
  );
}
