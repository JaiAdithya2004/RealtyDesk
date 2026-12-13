import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, Navigate, useLocation, useParams, useSearchParams } from "react-router-dom";
import { ApiError, buyerApi, companyApi } from "../api";
import { clearBuyer, useBuyer, type Buyer } from "../buyer";
import { ConsentCard, DeletionBanner } from "../components/Privacy";
import { Logo } from "../components/Site";
import { Alert } from "../ui";

type Msg = { id: number; role: "buyer" | "agent" | "staff"; content: string };
type Status = "ok" | "awaiting_approval" | "handoff";
type Site = { name: string };
type Privacy = { agreed: boolean; deletion: { due_at: string } | null };

const STARTERS = ["Show me 2 BHK under 1 crore", "3 BHK available hai kya?", "I want to book a site visit", "Please call me back"];

function conversationId(siteKey: string): string {
  const key = `conv:${siteKey}`;
  let id = localStorage.getItem(key);
  if (!id) {
    id = "web" + crypto.randomUUID().replace(/-/g, "");
    localStorage.setItem(key, id);
  }
  return id;
}

/** From the directory (/c/company) a buyer signs in first. A company's own link
    (/chat/key) is open. */
const STAGE_TEXT: Record<string, string> = {
  reading: "Reading your message…",
  planning: "Working out what you need…",
  lookup: "Looking up homes and visit times…",
  writing: "Writing your reply…",
  checking: "Double-checking the details…",
};

export default function ChatPage() {
  const { siteKey, companyId } = useParams();
  const buyer = useBuyer();
  const { pathname, search } = useLocation();
  if (!siteKey && !buyer) {
    return <Navigate to={`/signin?next=${encodeURIComponent(pathname + search)}`} replace />;
  }
  return <Chat key={siteKey ?? companyId} siteKeyParam={siteKey} companyId={companyId} buyer={buyer} />;
}

function Chat({ siteKeyParam: key, companyId, buyer }: { siteKeyParam?: string; companyId?: string; buyer: Buyer | null }) {
  // One saved conversation per company and per person using this browser.
  const siteKey = key ?? `company:${companyId}:${buyer?.email}`;
  const api = useMemo(
    () => (key ? buyerApi(key) : companyApi(companyId ?? "", buyer?.token ?? "")),
    [key, companyId, buyer?.token],
  );
  const params = useSearchParams()[0];
  const about = params.get("about");
  const opened = params.get("conv"); // from "My chats": open that earlier conversation
  const [convId, setConvId] = useState(() => {
    if (opened && /^[\w-]{16,80}$/.test(opened)) {
      localStorage.setItem(`conv:${siteKey}`, opened);
      return opened;
    }
    return conversationId(siteKey);
  });
  const [site, setSite] = useState<Site | null>(null);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [pending, setPending] = useState<string | null>(null);
  const [status, setStatus] = useState<Status>("ok");
  const [draft, setDraft] = useState(about ? `Tell me about ${about}` : "");
  const [error, setError] = useState<string | null>(null);
  const [privacy, setPrivacy] = useState<Privacy | null>(null);
  const [privacyBusy, setPrivacyBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);

  const loadPrivacy = useCallback(async () => {
    try {
      setPrivacy(await api.get<Privacy>(`/v1/privacy/status?conv_id=${convId}`));
    } catch {
      setPrivacy({ agreed: true, deletion: null }); // the server still enforces it on every message
    }
  }, [api, convId]);
  useEffect(() => void loadPrivacy(), [loadPrivacy]);

  async function requestDeletion() {
    if (!confirm("Delete your data? We will erase this chat and your details within 30 days. You can cancel before then.")) return;
    setPrivacyBusy(true);
    try {
      const r = await api.post<{ due_at: string }>("/v1/privacy/delete", { conv_id: convId });
      setPrivacy((p) => ({ agreed: p?.agreed ?? true, deletion: { due_at: r.due_at } }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPrivacyBusy(false);
    }
  }

  async function cancelDeletion() {
    setPrivacyBusy(true);
    try {
      await api.post("/v1/privacy/delete/cancel", { conv_id: convId });
      await loadPrivacy();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPrivacyBusy(false);
    }
  }

  const refresh = useCallback(async () => {
    const r = await api.get<{ messages: Msg[] }>(`/v1/chat/${convId}/messages?limit=100`);
    setMessages(r.messages);
  }, [api, convId]);

  useEffect(() => {
    api.get<Site>("/v1/site").then(setSite, (e: ApiError) => {
      if (e.code === "sign_in_required") clearBuyer(); // the session ran out
      else setError(e.message);
    });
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

  // While a reply is being made, ask the server which step it is on and say so.
  const [stage, setStage] = useState<string | null>(null);
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (!pending) {
      setStage(null);
      setSlow(false);
      return;
    }
    const slowTimer = setTimeout(() => setSlow(true), 12_000);
    const t = setInterval(() => {
      api
        .get<{ stage: string | null }>(`/v1/chat/${convId}/progress`)
        .then((r) => setStage(r.stage))
        .catch(() => {});
    }, 1200);
    return () => {
      clearInterval(t);
      clearTimeout(slowTimer);
    };
  }, [pending, api, convId]);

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
      if (e instanceof ApiError && (e.code === "consent_required" || e.code === "deletion_pending")) void loadPrivacy();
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
    <div className="blueprint flex h-dvh flex-col items-center sm:p-5">
      <div className="mb-3 hidden w-full max-w-2xl items-center justify-between sm:flex">
        <Logo />
        <Link to="/explore" className="text-sm text-muted hover:text-ink">
          ← All companies
        </Link>
      </div>
      <div className="rise flex min-h-0 w-full max-w-2xl flex-1 flex-col overflow-hidden border-line bg-white shadow-xl sm:rounded-lg sm:border">
      <header className="flex items-center justify-between gap-3 bg-ink px-5 py-4 text-white">
        <div className="flex items-center gap-3">
          <Link to="/explore" aria-label="Back to all companies" className="text-xl sm:hidden">
            ←
          </Link>
          <span className="flex size-10 items-center justify-center rounded-md bg-accent font-bold">{site?.name[0] ?? "F"}</span>
          <div>
            <h1 className="font-semibold">{site?.name ?? "Front desk"}</h1>
          </div>
        </div>
        <button onClick={restart} className="rounded-md bg-white/15 px-3 py-1.5 text-xs hover:bg-white/25">
          New chat
        </button>
      </header>

      <div className="flex-1 space-y-3 overflow-y-auto px-5 py-4">
        {privacy && !privacy.agreed && (
          <ConsentCard api={api} convId={convId} company={site?.name ?? "this company"} onAgreed={() => void loadPrivacy()} />
        )}
        {(!privacy || privacy.agreed) && messages.length === 0 && !pending && (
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
          <div key={m.id} className="rise">
            <Bubble role={m.role} text={m.content} />
          </div>
        ))}
        {pending && (
          <>
            <Bubble role="buyer" text={pending} />
            <div className="w-fit animate-pulse rounded-2xl bg-slate-100 px-4 py-2 text-sm text-slate-500">
              {slow ? "Still working on it, this can take a few seconds…" : (STAGE_TEXT[stage ?? ""] ?? "typing…")}
            </div>
          </>
        )}
        <div ref={end} />
      </div>

      <div className="space-y-2 border-t border-slate-200 px-5 py-3">
        {privacy?.deletion && <DeletionBanner due={privacy.deletion.due_at} onCancel={cancelDeletion} busy={privacyBusy} />}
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
            disabled={!!privacy && (!privacy.agreed || !!privacy.deletion)}
            className="flex-1 rounded-xl border border-slate-300 px-4 py-2.5 text-sm outline-none focus:border-indigo-500"
          />
          <button
            disabled={!draft.trim() || !!pending || (!!privacy && (!privacy.agreed || !!privacy.deletion))}
            className="rounded-xl bg-ink px-5 text-sm font-semibold text-white disabled:opacity-40"
          >
            Send
          </button>
        </form>
        <p className="text-[11px] text-slate-400">
          You're chatting with an AI. Details you share are saved so our team can contact you. Never share bank, card or
          ID numbers.{" "}
          <Link to="/privacy" className="underline">
            Privacy
          </Link>
          {!privacy?.deletion && (
            <>
              {" · "}
              <button onClick={requestDeletion} disabled={privacyBusy} className="underline">
                Delete my data
              </button>
            </>
          )}
        </p>
      </div>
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
