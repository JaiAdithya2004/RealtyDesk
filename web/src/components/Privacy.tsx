import { useState } from "react";
import { visitorApi } from "../api";
import { dateTime } from "../format";
import { Alert, Button, useLoad } from "../ui";

type Notice = {
  version: string;
  title: string;
  points: string[];
  followups: string;
  followups_hint: string;
  rights: string;
  agree: string;
};
type Lang = "en" | "hinglish";

const fill = (text: string, company: string) => text.replaceAll("{company}", company);

/** The wording buyers agree to. It comes from the server so the version always matches. */
export function NoticeText({ company, lang }: { company: string; lang: Lang }) {
  const { data, error } = useLoad(() => visitorApi().get<Notice>(`/v1/privacy/notice?lang=${lang}`), [lang]);
  if (error) return <Alert>{error}</Alert>;
  if (!data) return <p className="text-sm text-slate-500">Loading…</p>;
  return (
    <div className="space-y-3 text-sm text-slate-700">
      <h2 className="text-base font-bold text-ink">{fill(data.title, company)}</h2>
      <ul className="list-disc space-y-1.5 pl-5">
        {data.points.map((p) => (
          <li key={p}>{fill(p, company)}</li>
        ))}
      </ul>
      <p>{data.rights}</p>
    </div>
  );
}

type Api = { post: <T>(path: string, body: unknown) => Promise<T> };

/** Shown before the first message. Following up is a separate, optional yes. */
export function ConsentCard({
  api,
  convId,
  company,
  onAgreed,
}: {
  api: Api;
  convId: string;
  company: string;
  onAgreed: () => void;
}) {
  const [lang, setLang] = useState<Lang>("en");
  const [followups, setFollowups] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { data } = useLoad(() => visitorApi().get<Notice>(`/v1/privacy/notice?lang=${lang}`), [lang]);

  async function agree() {
    setBusy(true);
    setError(null);
    try {
      await api.post("/v1/privacy/consent", { conv_id: convId, followups });
      onAgreed();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-md space-y-4 py-4">
      <div className="flex justify-end gap-1 text-xs">
        {(["en", "hinglish"] as const).map((l) => (
          <button
            key={l}
            onClick={() => setLang(l)}
            className={`rounded-full px-2.5 py-1 ${lang === l ? "bg-ink text-white" : "border border-slate-300"}`}
          >
            {l === "en" ? "English" : "Hinglish"}
          </button>
        ))}
      </div>
      <NoticeText company={company} lang={lang} />
      <label className="flex items-start gap-2 rounded-lg bg-slate-50 p-3 text-sm">
        <input type="checkbox" checked={followups} onChange={(e) => setFollowups(e.target.checked)} className="mt-1" />
        <span>
          {data?.followups ?? "You may also message me with follow-ups about homes I looked at"}
          <span className="block text-xs text-slate-500">{data?.followups_hint}</span>
        </span>
      </label>
      {error && <Alert>{error}</Alert>}
      <Button className="w-full" disabled={busy} onClick={agree}>
        {busy ? "Please wait…" : (data?.agree ?? "I agree and want to continue")}
      </Button>
    </div>
  );
}

/** A deletion is waiting. The chat is paused until it is cancelled or done. */
export function DeletionBanner({ due, onCancel, busy }: { due: string; onCancel: () => void; busy: boolean }) {
  return (
    <Alert tone="amber">
      <span className="block">
        You asked us to delete your data. It will be gone by {dateTime(due)} at the latest, and this chat is paused.
      </span>
      <button onClick={onCancel} disabled={busy} className="mt-1 font-semibold underline">
        Cancel the deletion
      </button>
    </Alert>
  );
}
