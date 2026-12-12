import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { dateTime } from "../../format";
import { Alert, Button, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Visit = {
  visit_id: number;
  lead_name: string | null;
  lead_phone: string | null;
  project: string;
  starts_at: string;
};

const day = (iso: string) =>
  new Date(iso).toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long", timeZone: "Asia/Kolkata" });

export default function Visits() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error, refresh } = useLoad(() => api.get<{ visits: Visit[] }>("/v1/staff/visits"), [api], 30_000);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  async function cancel(id: number) {
    setFailure(null);
    try {
      await api.post(`/v1/staff/visits/${id}/cancel`, {});
    } catch (e) {
      setFailure((e as Error).message);
    } finally {
      setConfirming(null);
      await refresh();
    }
  }

  const byDay = new Map<string, Visit[]>();
  for (const v of data?.visits ?? []) byDay.set(day(v.starts_at), [...(byDay.get(day(v.starts_at)) ?? []), v]);

  return (
    <>
      <PageTitle title="Visits" hint="Booked automatically from your open times." />
      <div className="max-w-3xl space-y-4">
        {(error || failure) && <Alert>{error ?? failure}</Alert>}
        {data?.visits.length === 0 && <Empty>No upcoming visits.</Empty>}
        {[...byDay].map(([date, visits]) => (
          <Card key={date}>
            <h2 className="font-bold">{date}</h2>
            <ul className="mt-2 divide-y divide-line">
              {visits.map((v) => (
                <li key={v.visit_id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
                  <div>
                    <p className="font-semibold">
                      {dateTime(v.starts_at).split(", ").pop()} · {v.lead_name ?? "Unnamed buyer"}
                    </p>
                    <p className="text-muted">
                      {v.project} · {v.lead_phone ?? "no phone"}
                    </p>
                  </div>
                  {confirming === v.visit_id ? (
                    <div className="flex items-center gap-2">
                      <span className="text-muted">Cancel and tell the buyer?</span>
                      <Button variant="danger" onClick={() => void cancel(v.visit_id)}>
                        Yes, cancel
                      </Button>
                      <Button variant="ghost" onClick={() => setConfirming(null)}>
                        Keep
                      </Button>
                    </div>
                  ) : (
                    <button className="text-muted underline hover:text-ink" onClick={() => setConfirming(v.visit_id)}>
                      Cancel visit
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </Card>
        ))}
      </div>
    </>
  );
}
