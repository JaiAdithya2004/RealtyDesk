import { useState } from "react";
import { Link } from "react-router-dom";
import { visitorApi } from "../api";
import { useBuyer } from "../buyer";
import { Footer, Header } from "../components/Site";
import { inr } from "../format";
import { Alert, Empty, useLoad } from "../ui";

type Project = {
  name: string;
  city: string;
  locality: string;
  rera_id: string | null;
  bhk: number[];
  // Only sent to signed-in buyers, and only if the company shares them.
  available_units?: number;
  price_from_inr?: number | null;
  price_to_inr?: number | null;
  prices_as_of?: string | null;
  possession_date?: string;
};
type Company = { id: string; name: string; description: string | null; projects: Project[] };

const day = (iso: string) => new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

export default function Explore() {
  const buyer = useBuyer();
  const { data, error } = useLoad(
    () => visitorApi(buyer?.token).get<{ signed_in: boolean; companies: Company[] }>("/v1/directory"),
    [buyer?.token],
  );
  const signedIn = data?.signed_in ?? false;
  const open = (path: string) => (signedIn ? path : `/signin?next=${encodeURIComponent(path)}`);
  const [city, setCity] = useState("");
  const [bhk, setBhk] = useState(0);

  const all = data?.companies ?? [];
  const cities = [...new Set(all.flatMap((c) => c.projects.map((p) => p.city)))].sort();
  const sizes = [...new Set(all.flatMap((c) => c.projects.flatMap((p) => p.bhk)))].sort();
  const companies = all
    .map((c) => ({
      ...c,
      projects: c.projects.filter((p) => (!city || p.city === city) && (!bhk || p.bhk.includes(bhk))),
    }))
    .filter((c) => c.projects.length > 0);

  return (
    <div className="blueprint flex min-h-screen flex-col">
      <Header />
      <main className="mx-auto w-full max-w-6xl flex-1 px-5 py-12">
        <h1 className="rise text-4xl font-extrabold tracking-tight sm:text-5xl">Explore homes</h1>
        <p className="rise mt-3 max-w-xl text-muted" style={{ animationDelay: "0.08s" }}>
          {signedIn ? "Pick a company and ask its assistant anything, or book a visit." : "Browse companies and their projects."}
        </p>

        {data && !signedIn && (
          <div className="rise mt-6 flex flex-wrap items-center justify-between gap-4 rounded-lg bg-accent px-5 py-4 text-white">
            <p className="font-medium">Sign in to see prices, chat with a company and book a visit.</p>
            <Link to="/signin?next=/explore" className="rounded-md bg-white px-5 py-2.5 text-sm font-semibold text-ink hover:bg-slate-100">
              Sign in
            </Link>
          </div>
        )}

        <div className="mt-7 flex flex-wrap gap-2">
          <Chip on={!city} onClick={() => setCity("")}>
            All cities
          </Chip>
          {cities.map((c) => (
            <Chip key={c} on={city === c} onClick={() => setCity(c)}>
              {c}
            </Chip>
          ))}
          <span className="mx-2 w-px bg-line" />
          <Chip on={!bhk} onClick={() => setBhk(0)}>
            Any size
          </Chip>
          {sizes.map((n) => (
            <Chip key={n} on={bhk === n} onClick={() => setBhk(n)}>
              {n} BHK
            </Chip>
          ))}
        </div>

        <div className="mt-8 space-y-8">
          {error && <Alert>{error}</Alert>}
          {!data && !error && <p className="text-muted">Loading companies…</p>}
          {data && companies.length === 0 && <Empty>No homes match those filters.</Empty>}
          {companies.map((c, i) => (
            <section key={c.id} className="rise rounded-lg border border-line bg-white/80 p-5 sm:p-7" style={{ animationDelay: `${i * 0.12}s` }}>
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div className="flex items-center gap-3">
                  <span className="flex size-12 items-center justify-center rounded-md bg-accent text-xl font-bold text-white">
                    {c.name[0]}
                  </span>
                  <div>
                    <h2 className="text-xl font-bold">{c.name}</h2>
                    <p className="text-sm text-muted">
                      {c.projects.length} {c.projects.length === 1 ? "project" : "projects"}
                    </p>
                  </div>
                </div>
                {signedIn && (
                  <Link to={`/c/${c.id}`} className="rounded-md bg-ink px-5 py-2.5 text-sm font-semibold text-white hover:bg-slate-800">
                    Chat and book a visit →
                  </Link>
                )}
              </div>

              {c.description && <p className="mt-4 max-w-2xl text-sm text-muted">{c.description}</p>}

              <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {c.projects.map((p) => (
                  <Link
                    key={p.name}
                    to={open(`/c/${c.id}?about=${encodeURIComponent(p.name)}`)}
                    className="group rounded-md border border-line bg-paper p-4 transition duration-300 hover:-translate-y-1 hover:border-accent hover:shadow-lg"
                  >
                    <h3 className="font-semibold group-hover:text-accent">{p.name}</h3>
                    <p className="text-sm text-muted">
                      {p.locality}, {p.city}
                    </p>
                    {signedIn && (
                      <p className="mt-4 text-lg font-bold">
                        {p.price_from_inr && p.price_to_inr ? `${inr(p.price_from_inr)} – ${inr(p.price_to_inr)}` : "Price on request"}
                      </p>
                    )}
                    <p className={`text-sm text-muted ${signedIn ? "" : "mt-4"}`}>
                      {[
                        p.bhk.length ? `${p.bhk.join(", ")} BHK` : null,
                        p.available_units === undefined ? null : `${p.available_units} available`,
                        p.possession_date ? `ready by ${day(p.possession_date)}` : null,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                    <p className="mt-3 border-t border-line pt-2 text-xs text-slate-400">
                      {p.rera_id ? `Reg. no. ${p.rera_id}` : "RERA number not on file"}
                      {p.prices_as_of && ` · prices as of ${day(p.prices_as_of)}`}
                    </p>
                  </Link>
                ))}
              </div>
            </section>
          ))}
        </div>
      </main>
      <Footer />
    </div>
  );
}

function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      aria-pressed={on}
      className={`rounded-full border px-4 py-1.5 text-sm transition ${on ? "border-ink bg-ink text-white" : "border-line bg-white hover:border-ink"}`}
    >
      {children}
    </button>
  );
}
