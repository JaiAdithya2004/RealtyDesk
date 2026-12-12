import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { dateTime, label } from "../../format";
import { Alert, Badge, Button, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Item = {
  id: number;
  lead: { id: number; name: string | null; score: number | null; band: "hot" | "warm" | "cold" | null; has_email: boolean };
  trigger: "quiet" | "after_visit";
  status: string;
  body: string | null;
  reason: string | null;
  looked_at: string[];
  emailed: boolean;
  created_at: string;
  sent_at: string | null;
};

const WHY = { quiet: "Went quiet", after_visit: "Visited a home" } as const;
const bandTone = { hot: "rose", warm: "amber", cold: "slate" } as const;
const STATUS_TONE: Record<string, "green" | "amber" | "slate" | "rose"> = {
  sent: "green",
  pending_approval: "amber",
  flagged: "rose",
};

export default function Followups() {
  const { api } = useOutletContext<StaffContext>();
  const [view, setView] = useState<"open" | "history">("open");
  const { data, error, refresh } = useLoad(
    () => api.get<{ followups: Item[] }>(`/v1/staff/followups?view=${view}`),
    [api, view],
    30_000,
  );
  const [failure, setFailure] = useState<string | null>(null);

  async function act(id: number, what: "approve" | "reject" | "dismiss", body?: string) {
    setFailure(null);
    try {
      await api.post(`/v1/staff/followups/${id}/${what}`, what === "approve" ? { body } : {});
    } catch (e) {
      setFailure((e as Error).message);
    }
    await refresh();
  }

  return (
    <>
      <PageTitle
        title="Follow-ups"
        hint="The assistant watches for buyers who went quiet or just visited, decides whether to get in touch and writes the message. Nothing goes out without your say unless you switch on automatic sending in Company."
      />
      <div className="mb-3 flex gap-2">
        <Button variant={view === "open" ? "primary" : "ghost"} onClick={() => setView("open")}>
          Needs you
        </Button>
        <Button variant={view === "history" ? "primary" : "ghost"} onClick={() => setView("history")}>
          History
        </Button>
      </div>
      <div className="space-y-3">
        {(error || failure) && <Alert>{error ?? failure}</Alert>}
        {data?.followups.length === 0 && (
          <Empty>{view === "open" ? "Nothing needs you right now." : "Nothing here yet."}</Empty>
        )}
        {data?.followups.map((f) => (
          <FollowupCard key={f.id} f={f} onAct={act} history={view === "history"} />
        ))}
      </div>
    </>
  );
}

function FollowupCard({
  f,
  onAct,
  history,
}: {
  f: Item;
  onAct: (id: number, what: "approve" | "reject" | "dismiss", body?: string) => Promise<void>;
  history: boolean;
}) {
  const [text, setText] = useState(f.body ?? "");
  const [busy, setBusy] = useState(false);
  const run = async (what: "approve" | "reject" | "dismiss") => {
    setBusy(true);
    await onAct(f.id, what, text);
    setBusy(false);
  };
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{f.lead.name ?? "Unnamed buyer"}</span>
        {f.lead.band && (
          <Badge tone={bandTone[f.lead.band]}>
            {label(f.lead.band)} {f.lead.score}
          </Badge>
        )}
        <Badge tone="indigo">{WHY[f.trigger]}</Badge>
        <Badge tone={STATUS_TONE[f.status] ?? "slate"}>{label(f.status)}</Badge>
        <span className="text-xs text-slate-500">{dateTime(f.created_at)}</span>
      </div>

      {f.reason && (
        <p className="text-sm text-slate-600">
          <b className="font-medium text-slate-700">{f.status === "flagged" ? "Why a person is needed: " : "Why: "}</b>
          {f.reason}
        </p>
      )}
      {f.looked_at.length > 0 && (
        <p className="text-xs text-slate-500">The assistant checked: {f.looked_at.map(label).join(", ")}</p>
      )}

      {f.status === "pending_approval" && (
        <>
          <textarea
            rows={4}
            maxLength={600}
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
          />
          <p className="text-xs text-slate-500">
            Goes into their chat{f.lead.has_email ? " and to their email" : ""}. You can edit it first.
          </p>
          <div className="flex gap-2">
            <Button disabled={busy || !text.trim()} onClick={() => void run("approve")}>
              {text.trim() === (f.body ?? "").trim() ? "Send" : "Send my edit"}
            </Button>
            <Button variant="ghost" disabled={busy} onClick={() => void run("reject")}>
              Don't send
            </Button>
          </div>
        </>
      )}
      {f.status === "flagged" && (
        <Button variant="ghost" disabled={busy} onClick={() => void run("dismiss")}>
          I've handled it
        </Button>
      )}
      {history && f.body && (
        <p className="whitespace-pre-wrap rounded-lg bg-slate-50 p-3 text-sm text-slate-700">{f.body}</p>
      )}
      {f.status === "sent" && (
        <p className="text-xs text-slate-500">
          Sent {dateTime(f.sent_at)}
          {f.emailed ? " · emailed" : " · chat only"}
        </p>
      )}
    </Card>
  );
}
