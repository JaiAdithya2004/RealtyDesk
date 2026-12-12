import { useState } from "react";
import { visitorApi } from "../api";
import { useBuyer } from "../buyer";
import { NoticeText } from "../components/Privacy";
import { Header } from "../components/Site";
import { dateTime } from "../format";
import { Alert, Button, Card, Field, inputClass, useLoad } from "../ui";

type Account = { deletion: { due_at: string } | null; days: number };

export default function Privacy() {
  const [lang, setLang] = useState<"en" | "hinglish">("en");
  const buyer = useBuyer();
  return (
    <div className="blueprint min-h-screen">
      <Header />
      <main className="mx-auto w-full max-w-2xl space-y-5 px-5 py-10">
        <Card>
          <div className="mb-3 flex justify-end gap-1 text-xs">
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
          <NoticeText company="the company you chat with" lang={lang} />
        </Card>
        {buyer ? (
          <DeleteAccount token={buyer.token} />
        ) : (
          <Card>
            <h2 className="font-bold">Delete a chat</h2>
            <p className="mt-1 text-sm text-slate-600">
              Open the chat and choose "Delete my data" under the message box. To delete a whole account, sign in and
              come back to this page.
            </p>
          </Card>
        )}
      </main>
    </div>
  );
}

function DeleteAccount({ token }: { token: string }) {
  const api = visitorApi(token);
  const { data, error, refresh } = useLoad(() => api.get<Account>("/v1/privacy/account"), [token]);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function act(path: string, body: unknown) {
    setBusy(true);
    setProblem(null);
    try {
      await api.post(path, body);
      setPassword("");
      await refresh();
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="space-y-3">
      <h2 className="font-bold">Delete my account</h2>
      {error && <Alert>{error}</Alert>}
      {data?.deletion ? (
        <>
          <Alert tone="amber">
            Your account and every chat you had with companies will be deleted by {dateTime(data.deletion.due_at)} at the
            latest.
          </Alert>
          <Button variant="ghost" disabled={busy} onClick={() => act("/v1/privacy/account/cancel", {})}>
            Cancel the deletion
          </Button>
        </>
      ) : (
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (confirm(`Delete your account and all your chats? This is finished within ${data?.days ?? 30} days. You can cancel before then.`))
              void act("/v1/privacy/account/delete", { password });
          }}
        >
          <p className="text-sm text-slate-600">
            This removes your account, your chats with every company, your visit requests and your saved details. Your
            upcoming visits will be cancelled. Type your password to confirm.
          </p>
          <Field label="Password">
            <input
              required
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className={inputClass}
            />
          </Field>
          <Button variant="danger" disabled={busy || !password}>
            Delete my account
          </Button>
        </form>
      )}
      {problem && <Alert>{problem}</Alert>}
    </Card>
  );
}
