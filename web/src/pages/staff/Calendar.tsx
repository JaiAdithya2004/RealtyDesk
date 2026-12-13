import { useEffect, useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { API_URL } from "../../api";
import { dateTime } from "../../format";
import { Alert, Badge, Button, Card, Field, PageTitle, inputClass, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Schedule = {
  week: Record<string, string[]>;
  slot_minutes: number;
  horizon_days: number;
  same_day: boolean;
  min_notice_hours: number;
  closed_dates: string[];
};
type View = {
  schedule: Schedule;
  days: string[];
  feed_path: string | null;
  busy: {
    connected: boolean;
    last_checked: string | null;
    error: string | null;
    busy_times_ahead: number;
    confirmed_visits_in_busy_times: number;
  };
  slots_ahead: { open: number; closed: number; taken: number };
  changed?: Record<string, number>;
  result?: { busy_times: number; unreadable_repeats: number; slots_closed: number; slots_reopened: number } | null;
};

const NAMES: Record<string, string> = {
  mon: "Monday",
  tue: "Tuesday",
  wed: "Wednesday",
  thu: "Thursday",
  fri: "Friday",
  sat: "Saturday",
  sun: "Sunday",
};
const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"];

/** "Mon to Fri 11:00, 14:00" style lines: neighbouring days with the same times are grouped. */
function summary(week: Record<string, string[]>): { days: string; times: string }[] {
  const keys = Object.keys(NAMES);
  const out: { from: number; to: number; times: string }[] = [];
  keys.forEach((d, i) => {
    const times = (week[d] ?? []).join(", ") || "closed";
    const last = out[out.length - 1];
    if (last && last.times === times) last.to = i;
    else out.push({ from: i, to: i, times });
  });
  const short = (i: number) => NAMES[keys[i]].slice(0, 3);
  return out.map((g) => ({
    days: g.from === g.to ? short(g.from) : `${short(g.from)} to ${short(g.to)}`,
    times: g.times,
  }));
}

const toMinutes = (t: string) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3));
const toTime = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

export default function Calendar() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error } = useLoad(() => api.get<View>("/v1/staff/calendar"), [api]);
  return (
    <>
      <PageTitle
        title="Calendar"
        hint="Choose when buyers can book site visits, and keep them out of times you are busy."
      />
      {error && <Alert>{error}</Alert>}
      {data && <Body initial={data} />}
    </>
  );
}

function Body({ initial }: { initial: View }) {
  const { api } = useOutletContext<StaffContext>();
  const [v, setV] = useState<View>(initial);
  const [s, setS] = useState<Schedule>(initial.schedule);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const dirty = JSON.stringify(s) !== JSON.stringify(v.schedule);

  async function run(fn: () => Promise<View>, done: (r: View) => string | null) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      const r = await fn();
      setV(r);
      setS(r.schedule);
      setNote(done(r));
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const save = () =>
    run(
      () => api.post<View>("/v1/staff/calendar", s),
      (r) => `Saved. ${r.changed?.opened ?? 0} new times opened, ${r.changed?.closed ?? 0} closed.`,
    );

  return (
    <div className="max-w-5xl space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-semibold">Next {s.horizon_days} days</span>
        <Badge tone="green">{v.slots_ahead.open} open</Badge>
        <Badge tone="amber">{v.slots_ahead.taken} taken</Badge>
        <Badge>{v.slots_ahead.closed} closed</Badge>
        <span className="text-xs text-slate-500">across all your projects</span>
      </div>
      <div className="grid items-start gap-4 lg:grid-cols-[1.4fr_1fr]">
      <div className="space-y-4">
        <Times s={s} setS={setS} />
        <Rules s={s} setS={setS} />
        <div className="flex items-center gap-3">
          <Button onClick={save} disabled={busy || !dirty}>
            {busy ? "Saving…" : "Save visit times"}
          </Button>
          {dirty && <span className="text-sm text-amber-700">Not saved yet</span>}
          {problem && <Alert>{problem}</Alert>}
          {note && !problem && <span className="text-sm text-emerald-700">{note}</span>}
        </div>
        <p className="text-xs text-slate-500">
          A time that a buyer already holds or has booked is never changed, even if you remove it here. Times you
          remove are closed, not deleted.
        </p>
      </div>
      <div className="space-y-4">
        <Card className="space-y-2">
          <h2 className="font-bold">Your Google Calendar</h2>
          <p className="text-sm text-slate-600">
            Connect it once and every confirmed visit is added to your own calendar, and removed if the buyer cancels.
          </p>
          <Link to="/staff/integrations" className="inline-block text-sm font-semibold underline">
            Connect on the Connections page
          </Link>
        </Card>
        <Connect v={v} run={run} busy={busy} />
        <details className="rounded-2xl border border-line bg-white p-4">
          <summary className="cursor-pointer font-bold">Outlook, Apple or another calendar</summary>
          <div className="mt-3">
            <Feed v={v} run={run} busy={busy} />
          </div>
        </details>
      </div>
      </div>
    </div>
  );
}

function Times({ s, setS }: { s: Schedule; setS: (s: Schedule) => void }) {
  const [from, setFrom] = useState("10:00");
  const [to, setTo] = useState("18:00");
  const [every, setEvery] = useState(60);
  const [byDay, setByDay] = useState(false);

  const setDay = (d: string, times: string[]) =>
    setS({ ...s, week: { ...s.week, [d]: [...new Set(times)].sort() } });

  function fill(days: string[]) {
    const step = Math.max(every, s.slot_minutes); // visits may not overlap
    const times: string[] = [];
    for (let m = toMinutes(from); m <= toMinutes(to) && m + s.slot_minutes <= 24 * 60; m += step) {
      times.push(toTime(m));
    }
    setS({ ...s, week: { ...s.week, ...Object.fromEntries(days.map((d) => [d, times])) } });
  }

  return (
    <Card className="space-y-4">
      <h2 className="font-bold">Visit times each week</h2>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Each visit lasts" hint="minutes">
          <input
            type="number"
            min={15}
            max={180}
            step={5}
            value={s.slot_minutes}
            onChange={(e) => setS({ ...s, slot_minutes: Number(e.target.value) })}
            className={inputClass}
          />
        </Field>
        <Field label="Open times for" hint="days ahead">
          <input
            type="number"
            min={1}
            max={60}
            value={s.horizon_days}
            onChange={(e) => setS({ ...s, horizon_days: Number(e.target.value) })}
            className={inputClass}
          />
        </Field>
      </div>

      <div className="rounded-lg bg-slate-50 p-3 text-sm">
        <p className="mb-2 font-medium">Quick fill</p>
        <div className="flex flex-wrap items-end gap-2">
          <label className="text-xs">
            From
            <input type="time" value={from} onChange={(e) => setFrom(e.target.value)} className={inputClass} />
          </label>
          <label className="text-xs">
            To
            <input type="time" value={to} onChange={(e) => setTo(e.target.value)} className={inputClass} />
          </label>
          <label className="text-xs">
            Every (min)
            <input
              type="number"
              min={15}
              step={15}
              value={every}
              onChange={(e) => setEvery(Number(e.target.value))}
              className={inputClass}
            />
          </label>
          <Button type="button" variant="ghost" onClick={() => fill(WEEKDAYS)}>
            Mon to Fri
          </Button>
          <Button type="button" variant="ghost" onClick={() => fill(Object.keys(NAMES))}>
            Every day
          </Button>
        </div>
      </div>

      <div className="space-y-1 text-sm">
        {summary(s.week).map((l) => (
          <p key={l.days}>
            <span className="font-medium">{l.days}</span>{" "}
            <span className="text-slate-600">{l.times}</span>
          </p>
        ))}
      </div>
      <Button type="button" variant="ghost" onClick={() => setByDay(!byDay)}>
        {byDay ? "Hide day-by-day times" : "Edit by day"}
      </Button>
      {byDay && (
        <ul className="divide-y divide-slate-100">
          {Object.keys(NAMES).map((d) => (
            <DayRow key={d} name={NAMES[d]} times={s.week[d] ?? []} onChange={(t) => setDay(d, t)} />
          ))}
        </ul>
      )}
    </Card>
  );
}

function DayRow({ name, times, onChange }: { name: string; times: string[]; onChange: (t: string[]) => void }) {
  const [adding, setAdding] = useState("");
  return (
    <li className="flex flex-wrap items-center gap-2 py-2">
      <span className="w-24 text-sm font-medium">{name}</span>
      {times.length === 0 && <span className="text-sm text-slate-400">Closed</span>}
      {times.map((t) => (
        <span key={t} className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2.5 py-1 text-sm text-indigo-800">
          {t}
          <button
            type="button"
            aria-label={`Remove ${t} on ${name}`}
            onClick={() => onChange(times.filter((x) => x !== t))}
            className="text-indigo-400 hover:text-indigo-900"
          >
            ×
          </button>
        </span>
      ))}
      <span className="ml-auto flex items-center gap-1">
        <input
          type="time"
          aria-label={`Add a time on ${name}`}
          value={adding}
          onChange={(e) => setAdding(e.target.value)}
          className="rounded-lg border border-slate-300 px-2 py-1 text-sm"
        />
        <Button
          type="button"
          variant="ghost"
          className="!px-2 !py-1"
          disabled={!adding}
          onClick={() => {
            onChange([...times, adding]);
            setAdding("");
          }}
        >
          Add
        </Button>
      </span>
    </li>
  );
}

function Rules({ s, setS }: { s: Schedule; setS: (s: Schedule) => void }) {
  const [date, setDate] = useState("");
  return (
    <Card className="space-y-4">
      <h2 className="font-bold">Same day and days off</h2>
      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          checked={s.same_day}
          onChange={(e) => setS({ ...s, same_day: e.target.checked })}
          className="mt-1"
        />
        <span>
          Let buyers book a time later today
          <span className="block text-xs text-slate-500">Otherwise the first bookable day is tomorrow.</span>
        </span>
      </label>
      {s.same_day && (
        <Field label="Notice needed" hint="hours before the visit">
          <input
            type="number"
            min={0}
            max={72}
            value={s.min_notice_hours}
            onChange={(e) => setS({ ...s, min_notice_hours: Number(e.target.value) })}
            className={`${inputClass} max-w-32`}
          />
        </Field>
      )}
      <div>
        <p className="text-sm font-medium">Days off (holidays)</p>
        <div className="mt-2 flex flex-wrap gap-2">
          {s.closed_dates.length === 0 && <span className="text-sm text-slate-400">None</span>}
          {s.closed_dates.map((d) => (
            <span key={d} className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-1 text-sm text-rose-800">
              {d}
              <button
                type="button"
                aria-label={`Remove ${d}`}
                onClick={() => setS({ ...s, closed_dates: s.closed_dates.filter((x) => x !== d) })}
              >
                ×
              </button>
            </span>
          ))}
        </div>
        <div className="mt-2 flex gap-2">
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} className="rounded-lg border border-slate-300 px-2 py-1 text-sm" />
          <Button
            type="button"
            variant="ghost"
            className="!px-3 !py-1"
            disabled={!date}
            onClick={() => {
              setS({ ...s, closed_dates: [...new Set([...s.closed_dates, date])].sort() });
              setDate("");
            }}
          >
            Close this day
          </Button>
        </div>
      </div>
    </Card>
  );
}

type Runner = (fn: () => Promise<View>, done: (r: View) => string | null) => Promise<void>;

function Feed({ v, run, busy }: { v: View; run: Runner; busy: boolean }) {
  const { api } = useOutletContext<StaffContext>();
  const url = v.feed_path ? API_URL + v.feed_path : null;
  const [copied, setCopied] = useState(false);
  useEffect(() => setCopied(false), [url]);
  return (
    <div className="space-y-3">
      <h2 className="font-bold">See visits in your calendar</h2>
      <p className="text-sm text-slate-600">
        Subscribe to this address in Google Calendar (Other calendars, From URL), Outlook or Apple Calendar. Booked
        visits appear there and update by themselves. It shows the time, the project and the buyer's first name only.
      </p>
      {url ? (
        <>
          <input readOnly value={url} onFocus={(e) => e.currentTarget.select()} className={`${inputClass} font-mono text-xs`} />
          <div className="flex gap-2">
            <Button
              variant="ghost"
              onClick={() => navigator.clipboard.writeText(url).then(() => setCopied(true))}
            >
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button
              variant="danger"
              disabled={busy}
              onClick={() => {
                if (confirm("Replace the address? Calendars using the old one will stop updating."))
                  void run(() => api.post<View>("/v1/staff/calendar/feed-link", {}), () => "New address created.");
              }}
            >
              Replace address
            </Button>
          </div>
          <p className="text-xs text-slate-500">Anyone with this address can see your visit times. Replace it if it leaks.</p>
        </>
      ) : (
        <Button disabled={busy} onClick={() => run(() => api.post<View>("/v1/staff/calendar/feed-link", {}), () => null)}>
          Create my calendar address
        </Button>
      )}
    </div>
  );
}

function Connect({ v, run, busy }: { v: View; run: Runner; busy: boolean }) {
  const { api } = useOutletContext<StaffContext>();
  const [url, setUrl] = useState("");
  const b = v.busy;
  return (
    <Card className="space-y-3">
      <h2 className="font-bold">Keep visits out of your busy times</h2>
      <p className="text-sm text-slate-600">
        Paste the private address of your own calendar (Google Calendar: Settings, your calendar, "Secret address in
        iCal format"). We read only when you are busy, never the titles or guests, and close those visit times.
        All-day events close the whole day.
      </p>
      {b.connected ? (
        <>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={b.error ? "rose" : "green"}>{b.error ? "Problem" : "Connected"}</Badge>
            {b.last_checked && <span className="text-slate-500">Checked {dateTime(b.last_checked)}</span>}
          </div>
          {b.error && <Alert>{b.error}</Alert>}
          <p className="text-sm">
            {b.busy_times_ahead} busy times ahead.
            {b.confirmed_visits_in_busy_times > 0 && (
              <span className="text-amber-700">
                {" "}
                {b.confirmed_visits_in_busy_times} confirmed visit(s) fall in a busy time: please check them.
              </span>
            )}
          </p>
          {v.result && v.result.unreadable_repeats > 0 && (
            <Alert tone="amber">
              {v.result.unreadable_repeats} repeating event(s) use a pattern we cannot read, so only their first time is
              blocked.
            </Alert>
          )}
          <div className="flex gap-2">
            <Button
              variant="ghost"
              disabled={busy}
              onClick={() => run(() => api.post<View>("/v1/staff/calendar/busy-refresh", {}), (r) => `Read ${r.result?.busy_times ?? 0} busy times.`)}
            >
              Check now
            </Button>
            <Button
              variant="danger"
              disabled={busy}
              onClick={() => run(() => api.post<View>("/v1/staff/calendar/busy-url", { url: null }), () => "Disconnected. Closed times reopened.")}
            >
              Disconnect
            </Button>
          </div>
        </>
      ) : (
        <form
          className="space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            void run(
              () => api.post<View>("/v1/staff/calendar/busy-url", { url }),
              (r) => `Connected. ${r.result?.busy_times ?? 0} busy times found, ${r.result?.slots_closed ?? 0} visit times closed.`,
            ).then(() => setUrl(""));
          }}
        >
          <input
            required
            type="url"
            placeholder="https://calendar.google.com/calendar/ical/…/basic.ics"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            className={inputClass}
          />
          <Button type="submit" disabled={busy || !url}>
            Connect calendar
          </Button>
        </form>
      )}
    </Card>
  );
}
