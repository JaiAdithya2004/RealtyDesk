import { useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { dateTime } from "../../format";
import { Alert, Button, Card, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Booking = {
  visit_id: number;
  lead_name: string | null;
  lead_phone: string | null;
  starts_at: string;
  project: string;
};
type Data = {
  company: string;
  listed: boolean;
  counts: {
    new_leads: number;
    pending_visits: number;
    booked_last_day: number;
    open_handoffs: number;
    available_homes: number;
    stale_prices: number;
  };
  booked_last_day: Booking[];
  upcoming_visits: Booking[];
  setup: { profile: boolean; alert_email: boolean; listings: boolean; documents: boolean; listed: boolean };
};

const STEPS = [
  ["profile", "Fill in your company profile", "/staff/company"],
  ["alert_email", "Add the email that should get alerts", "/staff/company"],
  ["listings", "Add your homes", "/staff/listings"],
  ["documents", "Upload a brochure or FAQ", "/staff/data"],
] as const;

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export default function Overview() {
  const { api, me } = useOutletContext<StaffContext>();
  const { data, error } = useLoad(() => api.get<Data>("/v1/staff/overview"), [api], 30_000);

  if (error && !data) return <Alert>{error}</Alert>;
  if (!data) return <p className="text-muted">Loading…</p>;
  const c = data.counts;

  const stats = [
    [c.booked_last_day, "Visits booked today", "/staff/visits"],
    [c.open_handoffs, "Buyers waiting for you", "/staff/handoffs"],
    [c.new_leads, "New leads this week", "/staff/leads"],
    [c.available_homes, "Homes available", "/staff/listings"],
  ] as const;

  const todo = [
    c.pending_visits && {
      text: `${plural(c.pending_visits, "visit request")} waiting for your yes or no`,
      to: "/staff/approvals",
      action: "Review",
    },
    c.open_handoffs && {
      text: `${plural(c.open_handoffs, "buyer")} asked for a person`,
      to: "/staff/handoffs",
      action: "Open",
    },
    c.stale_prices && {
      text: `${plural(c.stale_prices, "price")} not confirmed recently, so the assistant treats them as out of date`,
      to: "/staff/listings",
      action: "Check prices",
    },
  ].filter((x) => !!x);

  const stepsLeft = STEPS.filter(([key]) => !data.setup[key]).length;

  return (
    <>
      <PageTitle title={`Hi, ${me.name.split(" ")[0]}`} hint={data.company} />

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        {stats.map(([n, text, to]) => (
          <Link
            key={text}
            to={to}
            className="rise rounded-lg border border-line bg-white p-5 transition hover:-translate-y-0.5 hover:border-accent hover:shadow-md"
          >
            <p className="text-4xl font-extrabold tabular-nums">{n}</p>
            <p className="mt-1 text-sm text-muted">{text}</p>
          </Link>
        ))}
      </div>

      <div className="mt-6 grid items-start gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          {data.booked_last_day.length > 0 && (
            <Card className="border-ok">
              <h2 className="font-bold">New bookings in the last 24 hours</h2>
              <ul className="mt-2 divide-y divide-line">
                {data.booked_last_day.map((v) => (
                  <li key={v.visit_id} className="flex flex-wrap justify-between gap-2 py-3 text-sm">
                    <span>
                      <b className="font-semibold">{v.lead_name ?? "Unnamed buyer"}</b> · {v.lead_phone ?? "no phone"} ·{" "}
                      {v.project}
                    </span>
                    <span className="text-muted">{dateTime(v.starts_at)}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card>
            <h2 className="font-bold">Needs your attention</h2>
            {todo.length === 0 && <p className="mt-2 text-sm text-muted">All caught up.</p>}
            <ul className="mt-2 divide-y divide-line">
              {todo.map((t) => (
                <li key={t.to} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
                  <span>{t.text}</span>
                  <Link to={t.to} className="font-semibold text-accent hover:underline">
                    {t.action} →
                  </Link>
                </li>
              ))}
            </ul>
          </Card>

          <Card>
            <div className="flex justify-between gap-3">
              <h2 className="font-bold">Upcoming visits</h2>
              <Link to="/staff/visits" className="text-sm font-semibold text-accent hover:underline">
                See all →
              </Link>
            </div>
            {data.upcoming_visits.length === 0 && (
              <p className="mt-2 text-sm text-muted">No visits yet. Bookings show up here.</p>
            )}
            <ul className="mt-2 divide-y divide-line">
              {data.upcoming_visits.map((v) => (
                <li key={v.visit_id} className="flex flex-wrap justify-between gap-2 py-3 text-sm">
                  <span>
                    <b className="font-semibold">{v.lead_name ?? "Unnamed buyer"}</b> · {v.project}
                  </span>
                  <span className="text-muted">{dateTime(v.starts_at)}</span>
                </li>
              ))}
            </ul>
          </Card>
        </div>

        <div className="space-y-4">
          {stepsLeft > 0 && (
            <Card>
              <h2 className="font-bold">Finish setting up</h2>
              <p className="text-sm text-muted">{plural(stepsLeft, "step")} left</p>
              <ul className="mt-3 space-y-2 text-sm">
                {STEPS.map(([key, text, to]) => (
                  <li key={key} className="flex items-center gap-2">
                    <span
                      aria-hidden
                      className={`flex size-5 items-center justify-center rounded-full border text-xs ${data.setup[key] ? "border-ok bg-ok text-white" : "border-slate-300"}`}
                    >
                      {data.setup[key] ? "✓" : ""}
                    </span>
                    {data.setup[key] ? (
                      <span className="text-muted line-through">{text}</span>
                    ) : (
                      <Link to={to} className="font-medium hover:text-accent hover:underline">
                        {text}
                      </Link>
                    )}
                  </li>
                ))}
              </ul>
            </Card>
          )}
          <ShareLink listed={data.listed} companyId={me.tenant_id} />
        </div>
      </div>
    </>
  );
}

function ShareLink({ listed, companyId }: { listed: boolean; companyId: string }) {
  const [copied, setCopied] = useState(false);
  const url = `${window.location.origin}/c/${companyId}`;

  return (
    <Card>
      <h2 className="font-bold">Your chat link</h2>
      {listed ? (
        <>
          <p className="mt-1 text-sm text-muted">Put this on your website or send it on WhatsApp.</p>
          <p className="mt-3 break-all rounded-md bg-panel px-3 py-2 text-sm">{url}</p>
          <div className="mt-3 flex gap-2">
            <Button
              onClick={() =>
                void navigator.clipboard.writeText(url).then(() => {
                  setCopied(true);
                  setTimeout(() => setCopied(false), 2000);
                })
              }
            >
              {copied ? "Copied" : "Copy link"}
            </Button>
            <a href={url} target="_blank" rel="noreferrer" className="px-3 py-2 text-sm font-medium underline">
              Try it
            </a>
          </div>
        </>
      ) : (
        <p className="mt-1 text-sm text-muted">
          Your company isn't public yet. Once it is approved, your link appears here and you show up on Explore.
        </p>
      )}
    </Card>
  );
}
