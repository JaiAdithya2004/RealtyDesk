import { useOutletContext } from "react-router-dom";
import { dateTime, label } from "../../format";
import { Alert, Badge, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type GuardEvent = { id: number; guard: string; stage: string; action: string; at: string };

export default function Safety() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error } = useLoad(() => api.get<{ events: GuardEvent[] }>("/v1/staff/guard-events?limit=100"), [api]);
  return (
    <>
      <PageTitle title="Safety log" hint="Every time a guard blocked, redacted or escalated something." />
      {error && <Alert>{error}</Alert>}
      {data?.events.length === 0 && <Empty>No guard events yet.</Empty>}
      {!!data?.events.length && (
        <Card className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 text-xs uppercase text-slate-500">
              <tr>
                <th className="p-2">When</th>
                <th className="p-2">Guard</th>
                <th className="p-2">Stage</th>
                <th className="p-2">Action</th>
              </tr>
            </thead>
            <tbody>
              {data.events.map((e) => (
                <tr key={e.id} className="border-b border-slate-100 last:border-0">
                  <td className="p-2 text-slate-500">{dateTime(e.at)}</td>
                  <td className="p-2">{label(e.guard)}</td>
                  <td className="p-2">{e.stage}</td>
                  <td className="p-2">
                    <Badge tone="indigo">{label(e.action)}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </>
  );
}
