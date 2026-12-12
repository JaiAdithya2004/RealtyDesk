import { useEffect, useRef } from "react";

type GoogleId = {
  initialize: (o: {
    client_id: string;
    callback: (r: { credential: string }) => void;
  }) => void;
  renderButton: (el: HTMLElement, o: Record<string, unknown>) => void;
};
declare global {
  interface Window {
    google?: { accounts: { id: GoogleId } };
  }
}

const SRC = "https://accounts.google.com/gsi/client";

function load(): Promise<void> {
  return new Promise((resolve, reject) => {
    if (window.google) return resolve();
    const existing = document.querySelector<HTMLScriptElement>(
      `script[src="${SRC}"]`,
    );
    const s =
      existing ??
      Object.assign(document.createElement("script"), {
        src: SRC,
        async: true,
      });
    s.addEventListener("load", () => resolve());
    s.addEventListener("error", () =>
      reject(new Error("Google could not be loaded.")),
    );
    if (!existing) document.head.appendChild(s);
  });
}

/** Google's own "Continue with Google" button. We only ever receive a signed token. */
export function GoogleButton({
  clientId,
  onToken,
  onError,
}: {
  clientId: string;
  onToken: (t: string) => void;
  onError: (m: string) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const cb = useRef(onToken);
  cb.current = onToken;
  useEffect(() => {
    let live = true;
    load()
      .then(() => {
        if (!live || !box.current || !window.google) return;
        window.google.accounts.id.initialize({
          client_id: clientId,
          callback: (r) => cb.current(r.credential),
        });
        window.google.accounts.id.renderButton(box.current, {
          theme: "outline",
          size: "large",
          text: "continue_with",
          width: 320,
        });
      })
      .catch((e: Error) => live && onError(e.message));
    return () => {
      live = false;
    };
  }, [clientId, onError]);
  return <div ref={box} className="flex min-h-[44px] justify-center" />;
}
