/** Header, footer and small layout pieces shared by the public pages. */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { signOut, useBuyer } from "../buyer";

export function Logo() {
  return (
    <Link to="/" className="flex items-center gap-2" aria-label="RealtyDesk home">
      <svg viewBox="0 0 24 24" className="size-7">
        <path d="M12 2 22 7.5 12 13 2 7.5Z" fill="#7c2048" />
        <path d="M2 7.5 12 13v9L2 16.5Z" fill="#121317" />
        <path d="M22 7.5 12 13v9l10-5.5Z" fill="#3b3b39" />
      </svg>
      <span className="text-xl font-extrabold tracking-tight">RealtyDesk</span>
    </Link>
  );
}

export function Header() {
  const buyer = useBuyer();
  return (
    <header className="sticky top-0 z-20 border-b border-line/70 bg-paper/85 backdrop-blur">
      <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-5 py-3.5">
        <Logo />
        <nav className="flex items-center gap-1 text-sm text-muted sm:gap-5">
          <a href="/#how" className="hidden hover:text-ink md:block">
            How it works
          </a>
          <a href="/#faq" className="hidden hover:text-ink md:block">
            FAQ
          </a>
          <Link to="/explore" className="hidden hover:text-ink sm:block">
            Explore homes
          </Link>
          {buyer ? (
            <>
              <Link to="/chats" className="px-2 hover:text-ink">
                My chats
              </Link>
              <button onClick={() => void signOut()} className="px-2 hover:text-ink" title={buyer.email}>
                Sign out
              </button>
            </>
          ) : (
            <Link to="/signin?next=/explore" className="px-2 font-semibold text-ink hover:underline">
              Sign in
            </Link>
          )}
          <Link to="/staff" className="rounded-md bg-ink px-4 py-2 font-semibold text-white hover:bg-slate-800">
            Company sign in
          </Link>
        </nav>
      </div>
    </header>
  );
}

export function Footer() {
  return (
    <footer className="border-t border-line">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-5 py-8 text-sm text-muted">
        <Logo />
        <p>Prices and availability are provided by each company and can change.</p>
      </div>
    </footer>
  );
}

/** Fades its children up the first time they scroll into view. */
export function Reveal({ children, className = "" }: { children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || !("IntersectionObserver" in window)) return setSeen(true);
    const io = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setSeen(true);
          io.disconnect();
        }
      },
      { threshold: 0.12 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);
  return (
    <div ref={ref} className={`reveal ${seen ? "in" : ""} ${className}`}>
      {children}
    </div>
  );
}

/** Section with the small side label, as on an architect's drawing. */
export function Section({ id, label, children }: { id?: string; label: string; children: ReactNode }) {
  return (
    <section id={id} className="scroll-mt-20 border-t border-line">
      <div className="mx-auto grid max-w-6xl gap-6 px-5 py-20 md:grid-cols-[11rem_1fr]">
        <p className="h-fit border-l-2 border-ink pl-3 text-sm font-medium">{label}</p>
        <Reveal>{children}</Reveal>
      </div>
    </section>
  );
}
