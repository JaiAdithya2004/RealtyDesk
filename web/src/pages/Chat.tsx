import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { buyerApi } from "../api";
import { Alert } from "../ui";

type Msg = { id: number; role: "buyer" | "agent" | "staff"; content: string };
type Status = "ok" | "awaiting_approval" | "handoff";
type Site = { name: string; sample_data: boolean };

const STARTERS = ["Show me 2 BHK under 1 crore", "Baner mein 3 BHK available hai?", "I want to book a site visit"];

function conversationId(siteKey: string): string {
  const key = `conv:${siteKey}`;
  let id = localStorage.getItem(key);
  if (!id) {
    id = "web" + crypto.randomUUID().replace(/-/g, "");
    localStorage.setItem(key, id);
  }
  return id;
}

export default function Chat() {
  const { siteKey = "" } = useParams();
  const api = useMemo(() => buyerApi(siteKey), [siteKey]);
  const [convId, setConvId] = useState(() => conversationId(siteKey));
  const [site, setSite] = useState<Site | null>(null);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [pending, setPending] = useState<string | null>(null);
  const [status, setStatus] = useState<Status>("ok");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);

  const refresh = useCallback(async () => {
    const r = await api.get<{ messages: Msg[] }>(`/v1/chat/${convId}/messages?limit=100`);
    setMessages(r.messages);
  }, [api, convId]);

  useEffect(() => {
    api.get<Site>("/v1/site").then(setSite, (e: Error) => setError(e.message));
    refresh().catch(() => {});
  }, [api, refresh]);

  // While staff are deciding or taking over, poll for their reply.
  useEffect(() => {
    if (status === "ok") return;
    const t = setInterval(() => void refresh().catch(() => {}), 10_000);
    return () => clearInterval(t);
  }, [status, refresh]);

  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, pending]);

  async function send(text: string) {
    const message = text.trim();
    if (!message || pending) return;
    setPending(message);
    setDraft("");
    setError(null);
    try {
      const r = await api.post<{ status: Status }>("/v1/chat", { conv_id: convId, message });
      setStatus(r.status);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
      setDraft(message);
    } finally {
      setPending(null);
    }
  }

  function restart() {
    localStorage.removeItem(`conv:${siteKey}`);
    setMessages([]);
    setStatus("ok");
    setConvId(conversationId(siteKey));
  }

  return (
    <div className="mx-auto flex h-dvh max-w-2xl flex-col bg-white shadow-xl">
      <header className="flex items-center justify-between bg-gradient-to-r from-indigo-600 to-violet-600 px-5 py-4 text-white">
        <div>
          <h1 className="font-semibold">{site?.name ?? "Front desk"}</h1>
          <p className="text-xs text-indigo-100">AI assistant · English or Hinglish</p>
        </div>
        <button onClick={restart} className="rounded-md bg-white/15 px-3 py-1.5 text-xs hover:bg-white/25">
          New chat
        </button>
      </header>

      {site?.sample_data && (
        <div className="border-b border-amber-200 bg-amber-50 px-5 py-2 text-xs text-amber-900">
          Demo with sample data. Prices and availability are illustrative, not a real offer.
        </div>
      )}

      <div className="flex-1 space-y-3 overflow-y-auto px-5 py-4">
        {messages.length === 0 && !pending && (
          <div className="pt-6 text-center">
            <p className="text-slate-600">Hi! Ask me about homes, prices or site visits.</p>
            <div className="mt-4 flex flex-wrap justify-center gap-2">
              {STARTERS.map((s) => (
                <button
                  key={s}
                  onClick={() => void send(s)}
                  className="rounded-full border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <Bubble key={m.id} role={m.role} text={m.content} />
        ))}
        {pending && (
          <>
            <Bubble role="buyer" text={pending} />
            <div className="w-fit animate-pulse rounded-2xl bg-slate-100 px-4 py-2 text-sm text-slate-500">typing…</div>
          </>
        )}
        <div ref={end} />
      </div>

      <div className="space-y-2 border-t border-slate-200 px-5 py-3">
        {status === "awaiting_approval" && <Alert tone="amber">Your visit request is with our team for confirmation.</Alert>}
        {error && <Alert>{error}</Alert>}
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void send(draft);
          }}
        >
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            maxLength={2000}
            placeholder="Type your message…"
            aria-label="Message"
            className="flex-1 rounded-xl border border-slate-300 px-4 py-2.5 text-sm outline-none focus:border-indigo-500"
          />
          <button
            disabled={!draft.trim() || !!pending}
            className="rounded-xl bg-indigo-600 px-5 text-sm font-medium text-white disabled:opacity-40"
          >
            Send
          </button>
        </form>
        <p className="text-[11px] text-slate-400">
          You're chatting with an AI. Details you share are saved so our team can contact you. Never share bank, card or
          ID numbers.
        </p>
      </div>
    </div>
  );
}

function Bubble({ role, text }: { role: Msg["role"]; text: string }) {
  const mine = role === "buyer";
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div
        className={`max-w-[85%] whitespace-pre-wrap rounded-2xl px-4 py-2 text-sm ${mine ? "bg-indigo-600 text-white" : "bg-slate-100"}`}
      >
        {role === "staff" && <div className="mb-0.5 text-xs font-semibold text-indigo-700">Our team</div>}
        {text}
      </div>
    </div>
  );
}
