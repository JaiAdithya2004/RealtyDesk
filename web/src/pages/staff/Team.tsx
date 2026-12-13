import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Alert, Button, Card, Field, inputClass, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Member = { staff_id: string; name: string; email: string | null; role: "admin" | "staff"; active: boolean; status: "active" | "invited"; me: boolean };
type TeamData = { members: Member[]; email_on: boolean };

export default function Team() {
  const { api, me } = useOutletContext<StaffContext>();
  const [tick, setTick] = useState(0);
  const { data, error } = useLoad(() => api.get<TeamData>("/v1/staff/team"), [api, tick]);
  const [form, setForm] = useState({ name: "", email: "", role: "staff" });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "rose" | "green"; text: string } | null>(null);
  const [link, setLink] = useState<string | null>(null);

  if (me.role !== "admin") return <Alert>Only a company administrator can manage the team.</Alert>;

  async function act(job: () => Promise<void>) {
    setBusy(true);
    setMsg(null);
    try {
      await job();
      setTick((t) => t + 1);
    } catch (e) {
      setMsg({ tone: "rose", text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  const invite = (e: React.FormEvent) => {
    e.preventDefault();
    void act(async () => {
      const r = await api.post<{ link: string; emailed: boolean }>("/v1/staff/team/invite", form);
      setLink(r.link);
      setMsg({ tone: "green", text: r.emailed ? `Invitation sent to ${form.email}.` : "Email is off, so send them the link below yourself." });
      setForm({ name: "", email: "", role: "staff" });
    });
  };

  return (
    <>
      <PageTitle title="Team" hint="Invite colleagues. They choose their own password from the email link." />
      {error && <Alert>{error}</Alert>}
      {msg && <Alert tone={msg.tone}>{msg.text}</Alert>}
      {link && (
        <Card className="mb-4 text-sm">
          <p className="font-semibold">Invitation link (shown once)</p>
          <p className="mt-1 break-all text-muted">{link}</p>
        </Card>
      )}
      <Card className="mb-6">
        <form onSubmit={invite} className="grid gap-3 sm:grid-cols-4 sm:items-end">
          <Field label="Name">
            <input required maxLength={80} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className={inputClass} />
          </Field>
          <Field label="Work email">
            <input required type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} className={inputClass} />
          </Field>
          <Field label="Role" hint="Administrators can manage the team.">
            <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} className={inputClass}>
              <option value="staff">Staff</option>
              <option value="admin">Administrator</option>
            </select>
          </Field>
          <Button disabled={busy}>Send invitation</Button>
        </form>
      </Card>
      <div className="space-y-2">
        {data?.members.map((m) => (
          <Card key={m.staff_id} className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="font-semibold">
                {m.name} {m.me && <span className="text-xs font-normal text-muted">(you)</span>}
              </p>
              <p className="text-sm text-muted">
                {m.email ?? "access token only"} · {m.role === "admin" ? "Administrator" : "Staff"}
                {m.status === "invited" && " · invited, not joined yet"}
                {!m.active && " · disabled"}
              </p>
            </div>
            <div className="flex gap-2">
              {m.status === "invited" && (
                <Button disabled={busy} onClick={() => void act(async () => setLink((await api.post<{ link: string }>(`/v1/staff/team/${m.staff_id}/resend`, {})).link))}>
                  New link
                </Button>
              )}
              {!m.me && (
                <Button disabled={busy} onClick={() => void act(async () => void (await api.post(`/v1/staff/team/${m.staff_id}/${m.active ? "disable" : "enable"}`, {})))}>
                  {m.active ? "Disable" : "Enable"}
                </Button>
              )}
            </div>
          </Card>
        ))}
      </div>
    </>
  );
}
