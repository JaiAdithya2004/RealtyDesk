import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Alert, Button, Card, Field, inputClass, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Profile = {
  name: string;
  description: string;
  city: string;
  phone: string;
  alert_email: string;
  listed: boolean;
  hidden_fields: string[];
  followup_mode: "off" | "approval" | "auto";
};

const DETAILS = [
  ["price", "Prices", "Price range on your page, and prices in chat"],
  ["availability", "Homes available", "How many homes are left"],
  ["possession", "Possession date", "When buyers can move in"],
  ["unit_details", "Floor and facing", "Details of individual homes in chat"],
] as const;

const FOLLOWUP_MODES = [
  ["approval", "Ask me first", "The assistant writes a message and you approve, edit or skip it."],
  ["auto", "Send automatically", "The assistant sends within its limits: at most 2 per buyer, daytime only."],
  ["off", "Off", "No follow-ups."],
] as const;

export default function Company() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error } = useLoad(() => api.get<Profile>("/v1/staff/company"), [api]);
  return (
    <>
      <PageTitle title="Company profile" hint="What buyers see, and where we reach you." />
      {error && <Alert>{error}</Alert>}
      {data && <ProfileForm initial={data} />}
    </>
  );
}

function ProfileForm({ initial }: { initial: Profile }) {
  const { api } = useOutletContext<StaffContext>();
  const [p, setP] = useState(initial);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const set = (key: keyof Profile) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    setSaved(false);
    setP({ ...p, [key]: e.target.value });
  };

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const { name, description, city, phone, alert_email, hidden_fields, followup_mode } = p;
      const body = { name, description, city, phone, alert_email, hidden_fields, followup_mode };
      setP(await api.post<Profile>("/v1/staff/company", body));
      setSaved(true);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={save} className="grid max-w-4xl items-start gap-4 lg:grid-cols-2">
      <Card className="space-y-4">
        <h2 className="font-bold">Public details</h2>
        <Field label="Company name">
          <input required maxLength={120} value={p.name} onChange={set("name")} className={inputClass} />
        </Field>
        <Field label="About your company" hint={`${p.description.length}/500`}>
          <textarea
            rows={4}
            maxLength={500}
            value={p.description}
            onChange={set("description")}
            placeholder="What you build or sell, and where."
            className={inputClass}
          />
        </Field>
        <Field label="City">
          <input maxLength={120} value={p.city} onChange={set("city")} placeholder="Pune" className={inputClass} />
        </Field>
        <Field label="Office phone">
          <input type="tel" maxLength={20} value={p.phone} onChange={set("phone")} placeholder="+91 98765 43210" className={inputClass} />
        </Field>
      </Card>

      <div className="space-y-4">
        <Card className="space-y-3">
          <h2 className="font-bold">Email alerts</h2>
          <Field
            label="Send alerts to"
            hint="You get an email when a buyer books a visit or wants to talk to a person. Buyers never see this address."
          >
            <input type="email" maxLength={254} value={p.alert_email} onChange={set("alert_email")} placeholder="sales@yourfirm.com" className={inputClass} />
          </Field>
        </Card>
        <Card className="space-y-3">
          <h2 className="font-bold">What buyers can see</h2>
          <p className="text-xs text-slate-500">
            Only signed-in buyers see these. Untick anything you would rather tell them yourself. Your RERA number is
            always shown.
          </p>
          {DETAILS.map(([key, title, hint]) => (
            <label key={key} className="flex items-start gap-3 text-sm">
              <input
                type="checkbox"
                className="mt-1 size-4 accent-[#7c2048]"
                checked={!p.hidden_fields.includes(key)}
                onChange={(e) => {
                  setSaved(false);
                  const others = p.hidden_fields.filter((f) => f !== key);
                  setP({ ...p, hidden_fields: e.target.checked ? others : [...others, key] });
                }}
              />
              <span>
                <b className="font-medium">{title}</b>
                <span className="block text-xs text-slate-500">{hint}</span>
              </span>
            </label>
          ))}
        </Card>
        <Card className="space-y-3">
          <h2 className="font-bold">Follow-ups</h2>
          <p className="text-xs text-slate-500">
            The assistant checks for buyers who went quiet or just visited, decides whether to get in touch and writes
            the message. It never contacts anyone who asked it to stop.
          </p>
          {FOLLOWUP_MODES.map(([key, title, hint]) => (
            <label key={key} className="flex items-start gap-3 text-sm">
              <input
                type="radio"
                name="followup_mode"
                className="mt-1 size-4 accent-[#7c2048]"
                checked={p.followup_mode === key}
                onChange={() => {
                  setSaved(false);
                  setP({ ...p, followup_mode: key });
                }}
              />
              <span>
                <b className="font-medium">{title}</b>
                <span className="block text-xs text-slate-500">{hint}</span>
              </span>
            </label>
          ))}
        </Card>
        {error && <Alert>{error}</Alert>}
        {saved && <Alert tone="green">Saved.</Alert>}
        <Button disabled={busy || !p.name.trim()}>{busy ? "Saving…" : "Save changes"}</Button>
      </div>
    </form>
  );
}
