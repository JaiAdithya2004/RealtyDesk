import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { dateTime, inr, label } from "../../format";
import { Alert, Badge, Button, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Lead = {
  id: number;
  name: string | null;
  phone: string | null;
  bhk: number | null;
  budget_max_inr: number | null;
  locality_pref: string | null;
  status: string;
  score: number | null;
  band: "hot" | "warm" | "cold" | null;
  score_reasons: { label: string; points: number }[];
  updated_at: string;
  deletion_due: string | null;
  outcome: "bought" | "lost" | "deciding" | null;
  outcome_note: string | null;
  outcome_suggestion: { outcome: "bought" | "lost" | "deciding"; quote: string; reason: string } | null;
};
type Counts = { bought: number; lost: number; labelled: number; needed: number; min_each: number; ready_to_learn: boolean; suggestions_waiting: number };
const outcomeTone = { bought: "green", lost: "slate", deciding: "amber" } as const;
const outcomeText = { bought: "Bought", lost: "Lost", deciding: "Still deciding" } as const;
const bandTone = { hot: "rose", warm: "amber", cold: "slate" } as const;
type Brief = { body: string; verified: boolean } | null;
type Detail = { lead: Lead; visits: { id: number; status: string; project: string; starts_at: string }[]; brief: Brief };
type Msg = { id: number; role: string; content: string };

export default function Leads() {
  const { api } = useOutletContext<StaffContext>();
  const [byScore, setByScore] = useState(true);
  const { data, error } = useLoad(
    () => api.get<{ leads: Lead[] }>(`/v1/staff/leads?limit=100&sort=${byScore ? "score" : "recent"}`),
    [api, byScore],
    30_000,
  );
  const counts = useLoad(() => api.get<Counts>("/v1/staff/outcomes"), [api, byScore], 60_000);
  const [selected, setSelected] = useState<number | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const save = (format: "csv" | "crm") =>
    api
      .download(`/v1/staff/export/leads?format=${format}`)
      .then(() => setExportError(null))
      .catch((e: Error) => setExportError(e.message));
  return (
    <>
      <PageTitle title="Leads" hint="Score is points for what we know about a buyer. Click a lead to see why." />
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Button variant="ghost" onClick={() => setByScore(!byScore)}>
          {byScore ? "Sorted by score (click for latest)" : "Sorted by latest (click for score)"}
        </Button>
        <span className="ml-auto flex gap-2">
          <Button variant="ghost" onClick={() => save("csv")}>
            Download CSV
          </Button>
          <Button variant="ghost" onClick={() => save("crm")}>
            Download for CRM
          </Button>
        </span>
      </div>
      <p className="mb-3 text-xs text-slate-500">
        These files hold buyers' phone numbers and emails. "For CRM" uses the column names HubSpot and Zoho recognise.
      </p>
      {counts.data && (
        <p className="mb-3 rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-600">
          Outcomes recorded: <b>{counts.data.bought}</b> bought, <b>{counts.data.lost}</b> lost.{" "}
          {counts.data.ready_to_learn
            ? "That is enough to teach a prediction model."
            : `A prediction model needs ${counts.data.needed} (at least ${counts.data.min_each} of each) before it is worth training; ${counts.data.labelled} so far.`}
          {counts.data.suggestions_waiting > 0 && ` ${counts.data.suggestions_waiting} suggestion(s) waiting for you.`}
        </p>
      )}
      {exportError && <Alert>{exportError}</Alert>}
      {error && <Alert>{error}</Alert>}
      {data?.leads.length === 0 && <Empty>No leads yet. They appear when buyers chat.</Empty>}
      <div className="grid gap-4 lg:grid-cols-[22rem_1fr]">
        <ul className="space-y-2">
          {data?.leads.map((l) => (
            <li key={l.id}>
              <button
                onClick={() => setSelected(l.id)}
                className={`w-full rounded-xl border bg-white p-3 text-left text-sm ${selected === l.id ? "border-indigo-500 ring-1 ring-indigo-500" : "border-slate-200"}`}
              >
                <div className="flex justify-between gap-2">
                  <span className="font-medium">{l.name ?? "Unnamed buyer"}</span>
                  <span className="flex gap-1.5">
                    {l.deletion_due && <Badge tone="rose">Deletion requested</Badge>}
                    {l.outcome_suggestion && !l.outcome && <Badge tone="indigo">Suggestion</Badge>}
                    {l.outcome && <Badge tone={outcomeTone[l.outcome]}>{outcomeText[l.outcome]}</Badge>}
                    {l.band && (
                      <Badge tone={bandTone[l.band]}>
                        {label(l.band)} {l.score}
                      </Badge>
                    )}
                    <Badge tone={l.status === "handoff" ? "rose" : l.status === "visit_booked" ? "green" : "slate"}>
                      {label(l.status)}
                    </Badge>
                  </span>
                </div>
                <p className="mt-1 text-slate-500">
                  {l.bhk ? `${l.bhk} BHK · ` : ""}
                  {l.budget_max_inr ? `up to ${inr(l.budget_max_inr)}` : "budget unknown"}
                  {l.locality_pref ? ` · ${l.locality_pref}` : ""}
                </p>
              </button>
            </li>
          ))}
        </ul>
        {selected != null && <LeadDetail key={selected} id={selected} />}
      </div>
    </>
  );
}

function LeadDetail({ id }: { id: number }) {
  const { api } = useOutletContext<StaffContext>();
  const detail = useLoad(() => api.get<Detail>(`/v1/staff/leads/${id}`), [api, id]);
  const chat = useLoad(() => api.get<{ messages: Msg[] }>(`/v1/staff/leads/${id}/messages`), [api, id]);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const d = detail.data;
  if (detail.error) return <Alert>{detail.error}</Alert>;
  if (!d) return <p className="text-sm text-slate-500">Loading…</p>;

  async function makeBrief() {
    setBusy(true);
    setFailure(null);
    try {
      await api.post(`/v1/staff/leads/${id}/brief`, {});
      await detail.refresh();
    } catch (e) {
      setFailure((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function setOutcome(outcome: Lead["outcome"], note?: string) {
    setFailure(null);
    try {
      await api.post(`/v1/staff/leads/${id}/outcome`, { outcome, note: note || null });
      await detail.refresh();
    } catch (e) {
      setFailure((e as Error).message);
    }
  }

  async function answerSuggestion(action: "accept" | "dismiss") {
    setFailure(null);
    try {
      await api.post(`/v1/staff/leads/${id}/outcome/suggestion`, { action });
      await detail.refresh();
    } catch (e) {
      setFailure((e as Error).message);
    }
  }

  async function startDeletion() {
    if (!confirm("Start deleting this person's data? It is erased within 30 days at the latest, and you can erase it sooner from the Privacy page. Use this when they asked you directly.")) return;
    setFailure(null);
    try {
      await api.post("/v1/staff/privacy/start", { lead_id: id });
      await detail.refresh();
    } catch (e) {
      setFailure((e as Error).message);
    }
  }

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex items-start justify-between gap-2">
          <h2 className="font-semibold">{d.lead.name ?? "Unnamed buyer"}</h2>
          {d.lead.deletion_due ? (
            <Badge tone="rose">Deletion due {dateTime(d.lead.deletion_due)}</Badge>
          ) : (
            <button onClick={() => void startDeletion()} className="text-xs text-slate-500 underline hover:text-rose-700">
              Delete this person's data
            </button>
          )}
        </div>
        <p className="text-sm text-slate-600">
          {d.lead.phone ?? "no phone"} · updated {dateTime(d.lead.updated_at)}
        </p>
        {d.lead.score != null && d.lead.band && (
          <div className="mt-3 rounded-lg bg-slate-50 p-3 text-sm">
            <p className="font-medium">
              <Badge tone={bandTone[d.lead.band]}>{label(d.lead.band)}</Badge> score {d.lead.score} / 100
            </p>
            <ul className="mt-2 space-y-0.5 text-slate-600">
              {d.lead.score_reasons.map((r) => (
                <li key={r.label}>
                  <span className="inline-block w-9 font-medium">{r.points > 0 ? `+${r.points}` : r.points}</span>
                  {r.label}
                </li>
              ))}
            </ul>
          </div>
        )}
        {d.visits.map((v) => (
          <p key={v.id} className="mt-2 text-sm">
            <Badge tone={v.status === "confirmed" ? "green" : "amber"}>{label(v.status)}</Badge> {v.project} —{" "}
            {dateTime(v.starts_at)}
          </p>
        ))}
      </Card>
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-medium">What happened in the end?</h3>
          {d.lead.outcome && <Badge tone={outcomeTone[d.lead.outcome]}>{outcomeText[d.lead.outcome]}</Badge>}
        </div>
        {d.lead.outcome_suggestion && (
          <div className="rounded-lg border border-indigo-200 bg-indigo-50 p-3 text-sm">
            <p className="font-medium text-indigo-900">
              The assistant thinks: {outcomeText[d.lead.outcome_suggestion.outcome].toLowerCase()}
            </p>
            <p className="mt-1 italic text-slate-700">"{d.lead.outcome_suggestion.quote}"</p>
            <p className="mt-1 text-xs text-slate-500">{d.lead.outcome_suggestion.reason} It is only a guess: you decide.</p>
            <div className="mt-2 flex gap-2">
              <Button onClick={() => void answerSuggestion("accept")}>Yes, record it</Button>
              <Button variant="ghost" onClick={() => void answerSuggestion("dismiss")}>
                No
              </Button>
            </div>
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          {(["bought", "lost", "deciding"] as const).map((o) => (
            <Button
              key={o}
              variant={d.lead.outcome === o ? "primary" : "ghost"}
              onClick={() => {
                const note = o === "lost" ? (prompt("Why did they not buy? (optional)") ?? undefined) : undefined;
                void setOutcome(o, note);
              }}
            >
              {outcomeText[o]}
            </Button>
          ))}
          {d.lead.outcome && (
            <Button variant="ghost" onClick={() => void setOutcome(null)}>
              Not known yet
            </Button>
          )}
        </div>
        {d.lead.outcome_note && <p className="text-sm text-slate-600">{d.lead.outcome_note}</p>}
        <p className="text-xs text-slate-500">
          "Not known yet" and "still deciding" are never counted as lost. Bought and lost stop follow-ups.
        </p>
      </Card>
      <Card>
        <div className="flex items-center justify-between">
          <h3 className="font-medium">Lead brief</h3>
          <Button variant="ghost" disabled={busy} onClick={() => void makeBrief()}>
            {busy ? "Writing…" : d.brief ? "Refresh" : "Generate"}
          </Button>
        </div>
        {failure && (
          <div className="mt-2">
            <Alert>{failure}</Alert>
          </div>
        )}
        {d.brief ? (
          <>
            <div className="mt-2">
              <Badge tone={d.brief.verified ? "green" : "amber"}>
                {d.brief.verified ? "numbers verified" : "check numbers"}
              </Badge>
            </div>
            <p className="mt-2 whitespace-pre-wrap text-sm text-slate-700">{d.brief.body}</p>
          </>
        ) : (
          <p className="mt-2 text-sm text-slate-500">No brief yet.</p>
        )}
      </Card>
      <Card>
        <h3 className="font-medium">Conversation</h3>
        <div className="mt-3 max-h-96 space-y-2 overflow-y-auto text-sm">
          {chat.data?.messages.map((m) => (
            <p key={m.id}>
              <span className="mr-2 font-medium capitalize text-slate-500">{m.role}</span>
              <span className="whitespace-pre-wrap">{m.content}</span>
            </p>
          ))}
        </div>
      </Card>
    </div>
  );
}
