import { useState } from "react";
import { Link } from "react-router-dom";
import Building, { FloorPlan } from "../components/Building";
import { Footer, Header, Reveal, Section } from "../components/Site";

const STATS = [
  ["100%", "of prices checked against the company's own records"],
  ["2", "languages: English and Hinglish"],
  ["24/7", "visit booking, straight into the company's calendar"],
];

const STEPS = [
  {
    title: "Ask",
    text: "Type the way you talk. “Baner mein 2 BHK, 1 crore tak” works.",
    points: ["English or Hinglish", "No forms to fill first"],
    art: <ChatArt />,
  },
  {
    title: "Match",
    text: "See homes that fit your budget, size and area, with the reason each one fits.",
    points: ["Ranked on what you asked for", "Never on who you are"],
    art: <MatchArt />,
  },
  {
    title: "Book",
    text: "Pick a time for a site visit right in the chat.",
    points: ["Only open times are offered", "No waiting for a call back"],
    art: <SlotArt />,
  },
  {
    title: "Confirmed",
    text: "The time is yours the moment you pick it, and the company is told.",
    points: ["Booked instantly", "Ask for a person any time"],
    art: <DoneArt />,
  },
];

const FAQS = [
  ["Do I have to sign up?", "You can browse companies and projects without an account. Sign up, free, to see prices, chat and book visits."],
  ["Where do the prices come from?", "From the company's own records. The assistant is blocked from stating a figure that isn't there, and says so when a price is old."],
  ["Can I pay a booking amount in the chat?", "No, never. The assistant refuses payments and passes you to a person. Don't share card, bank or ID numbers."],
  ["Is it a real person?", "It's an AI assistant. It books visits from the company's calendar, and a person takes over when it can't help."],
  ["How does a company join?", "Companies are added by the platform team, then sign in to see leads and bookings and to manage their listings."],
  ["Who sees my phone number?", "Only the company you chat with or book a visit with."],
];

export default function Home() {
  return (
    <div className="blueprint min-h-screen">
      <Header />

      <section className="relative mx-auto grid max-w-6xl items-center gap-8 px-5 pb-20 pt-14 lg:grid-cols-[1.1fr_1fr] lg:pt-24">
        <FloorPlan className="pointer-events-none absolute -right-10 top-2 hidden w-[38rem] text-ink/10 lg:block" />
        <div className="relative">
          <p className="rise text-xs font-bold uppercase tracking-[0.2em] text-muted">Your AI front desk for property</p>
          <h1 className="rise mt-5 text-5xl font-extrabold leading-[1.02] tracking-tight sm:text-7xl" style={{ animationDelay: "0.08s" }}>
            Ask anything.
            <br />
            <span className="text-accent">Visit the right home.</span>
          </h1>
          <p className="rise mt-6 max-w-xl text-lg leading-relaxed text-muted" style={{ animationDelay: "0.18s" }}>
            One place to talk to property companies. Get straight answers on homes and prices, then book a visit, in
            English or Hinglish.
          </p>
          <div className="rise mt-9 grid max-w-xl gap-3 sm:grid-cols-2" style={{ animationDelay: "0.28s" }}>
            <Link to="/explore" className="group rounded-lg bg-ink p-5 text-white transition hover:-translate-y-0.5 hover:shadow-xl">
              <span className="block text-lg font-bold">I'm looking for a home</span>
              <span className="mt-1 block text-sm text-white/70">
                Browse companies and chat <span className="inline-block transition group-hover:translate-x-1">→</span>
              </span>
            </Link>
            <Link
              to="/staff"
              className="group rounded-lg border border-ink/25 bg-white/70 p-5 transition hover:-translate-y-0.5 hover:border-ink hover:shadow-xl"
            >
              <span className="block text-lg font-bold">I'm a property company</span>
              <span className="mt-1 block text-sm text-muted">
                Sign in to your dashboard <span className="inline-block transition group-hover:translate-x-1">→</span>
              </span>
            </Link>
          </div>
        </div>
        <div className="relative">
          <Building className="mx-auto w-full max-w-lg" />
          <Tag className="left-0 top-10" delay="2.4s">
            “2 BHK under 1 crore?”
          </Tag>
          <Tag className="bottom-8 right-0" delay="2.8s">
            <span className="mr-1.5 text-ok">●</span>Visit confirmed
          </Tag>
        </div>
      </section>

      <Section id="how" label="Why it's different">
        <h2 className="max-w-3xl text-3xl font-bold leading-tight tracking-tight sm:text-4xl">
          Property chats often guess. This one only says what the company can back up.
        </h2>
        <div className="mt-10 grid gap-6 sm:grid-cols-3">
          {STATS.map(([figure, text]) => (
            <div key={text} className="border-t border-ink/20 pt-5">
              <p className="text-5xl font-semibold tracking-tight">{figure}</p>
              <p className="mt-2 text-muted">{text}</p>
            </div>
          ))}
        </div>
        <div className="relative mt-12 rounded-md border border-line bg-panel p-6 sm:p-8">
          <Corner />
          <h3 className="text-xl font-semibold">What happens to your question</h3>
          {["Understands what you need", "Looks it up in the company's records", "Checks every number before replying"].map(
            (step, i) => (
              <div key={step} className="mt-6">
                <p className="text-sm">{step}</p>
                <div className="mt-2 h-2.5 overflow-hidden rounded-full bg-line">
                  <div
                    className={`grow h-full rounded-full ${i === 2 ? "bg-ok" : "bg-ink/70"}`}
                    style={{ width: `${(i + 1) * 33.4}%`, animationDelay: `${0.3 + i * 0.35}s` }}
                  />
                </div>
              </div>
            ),
          )}
        </div>
      </Section>

      <Section label="From question to visit">
        <h2 className="text-3xl font-bold tracking-tight sm:text-4xl">Four steps, one conversation</h2>
        <div className="mt-8 flex snap-x gap-5 overflow-x-auto pb-4">
          {STEPS.map((s, i) => (
            <article
              key={s.title}
              className="w-64 shrink-0 snap-start overflow-hidden rounded-lg border border-line bg-white transition duration-300 hover:-translate-y-1 hover:border-accent hover:shadow-lg"
            >
              <div className="flex h-40 items-center justify-center bg-gradient-to-br from-[#97785f] to-accent p-5">{s.art}</div>
              <div className="p-5">
                <p className="text-xs font-bold text-muted">STEP {i + 1}</p>
                <h3 className="mt-1 text-2xl font-semibold">{s.title}</h3>
                <div className="my-3 h-0.5 w-14 bg-accent" />
                <p className="text-sm leading-relaxed text-muted">{s.text}</p>
                <ul className="mt-3 space-y-1.5 text-sm text-muted">
                  {s.points.map((p) => (
                    <li key={p} className="flex gap-2">
                      <span className="text-accent">✓</span>
                      {p}
                    </li>
                  ))}
                </ul>
              </div>
            </article>
          ))}
        </div>
      </Section>

      <Section label="For companies">
        <div className="grid items-center gap-8 lg:grid-cols-2">
          <div>
            <h2 className="text-3xl font-bold tracking-tight sm:text-4xl">Your front desk, open all night</h2>
            <p className="mt-4 leading-relaxed text-muted">
              Every enquiry is answered and saved as a lead with a short brief. Visits go straight into your calendar, and your team steps in
              only when needed.
            </p>
            <Link to="/staff" className="mt-6 inline-block rounded-md bg-ink px-5 py-3 text-sm font-semibold text-white hover:bg-slate-800">
              Open the dashboard
            </Link>
          </div>
          <ul className="space-y-3">
            {[
              ["Visits booked for you", "Buyers pick a free time and you get an email."],
              ["Read lead briefs", "Budget, size and area at a glance, with numbers verified."],
              ["Upload your listings", "A spreadsheet for homes, PDFs for brochures."],
            ].map(([title, text]) => (
              <li key={title} className="rounded-md border border-line bg-white p-4">
                <p className="font-semibold">{title}</p>
                <p className="text-sm text-muted">{text}</p>
              </li>
            ))}
          </ul>
        </div>
      </Section>

      <Section id="faq" label="Questions">
        <h2 className="text-3xl font-bold tracking-tight sm:text-4xl">Common questions</h2>
        <div className="mt-8 grid items-start gap-3 md:grid-cols-2">
          {FAQS.map(([q, a]) => (
            <Faq key={q} q={q} a={a} />
          ))}
        </div>
      </Section>

      <Reveal className="mx-auto max-w-6xl px-5 py-20 text-center">
        <h2 className="text-4xl font-extrabold tracking-tight sm:text-5xl">Find your next home by asking.</h2>
        <Link to="/explore" className="mt-8 inline-block rounded-md bg-accent px-7 py-3.5 font-semibold text-white transition hover:bg-indigo-700">
          Explore homes
        </Link>
      </Reveal>

      <Footer />
    </div>
  );
}

function Tag({ children, className, delay }: { children: React.ReactNode; className: string; delay: string }) {
  return (
    <div className={`rise absolute ${className}`} style={{ animationDelay: delay }}>
      <div className="float rounded-md border border-line bg-white px-3.5 py-2 text-sm font-semibold shadow-lg">{children}</div>
    </div>
  );
}

function Corner() {
  return (
    <>
      <span className="absolute -left-1.5 -top-1.5 size-3.5 border-l border-t border-ink" />
      <span className="absolute -bottom-1.5 -right-1.5 size-3.5 border-b border-r border-ink" />
    </>
  );
}

function Faq({ q, a }: { q: string; a: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-md border border-line bg-white/75">
      <button onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full items-center justify-between gap-4 p-5 text-left">
        {q}
        <span className={`text-2xl font-light leading-none transition-transform duration-300 ${open ? "rotate-45" : ""}`}>+</span>
      </button>
      <div className={`grid transition-all duration-300 ${open ? "grid-rows-[1fr]" : "grid-rows-[0fr]"}`}>
        <p className={`overflow-hidden px-5 text-sm leading-relaxed text-muted ${open ? "visible" : "invisible"}`}>
          <span className="block pb-5">{a}</span>
        </p>
      </div>
    </div>
  );
}

/* Small drawings at the top of the step cards */
function ChatArt() {
  return (
    <div className="w-full space-y-2 text-xs">
      <p className="ml-auto w-fit rounded-xl bg-white px-3 py-1.5">2 BHK in Baner?</p>
      <p className="w-fit rounded-xl bg-white/85 px-3 py-1.5">Yes, here are some →</p>
    </div>
  );
}
function MatchArt() {
  return (
    <div className="w-full space-y-2 rounded-md bg-white p-3">
      {[92, 78, 55].map((w) => (
        <div key={w} className="h-2.5 rounded-full bg-indigo-100">
          <div className="h-full rounded-full bg-accent" style={{ width: `${w}%` }} />
        </div>
      ))}
    </div>
  );
}
function SlotArt() {
  return (
    <div className="grid w-full grid-cols-3 gap-2 rounded-md bg-white p-3 text-center text-xs">
      {["10:00", "11:30", "1:00", "2:30", "4:00", "5:30"].map((t) => (
        <span key={t} className={`rounded py-1.5 ${t === "11:30" ? "bg-accent text-white" : "bg-indigo-50"}`}>
          {t}
        </span>
      ))}
    </div>
  );
}
function DoneArt() {
  return (
    <div className="flex size-20 items-center justify-center rounded-full bg-white">
      <svg viewBox="0 0 24 24" className="size-10" fill="none" stroke="#2e7a57" strokeWidth="3" strokeLinecap="round">
        <path d="m5 13 4 4L19 7" />
      </svg>
    </div>
  );
}
