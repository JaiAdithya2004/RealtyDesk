import { useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { inr } from "../../format";
import { Alert, Badge, Button, Card, Empty, Field, inputClass, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Unit = {
  id: number;
  unit_no: string;
  bhk: number;
  carpet_sqft: number;
  floor: number;
  facing: string | null;
  price_inr: number;
  status: "available" | "held" | "sold";
  stale: boolean;
};
type Project = {
  id: number;
  name: string;
  city: string;
  locality: string;
  rera_id: string | null;
  possession_date: string | null;
  units: Unit[];
};

const TONE = { available: "green", held: "amber", sold: "slate" } as const;
const FACINGS = ["North", "North-East", "East", "South-East", "South", "South-West", "West", "North-West"];

/** Run one change, show its error, and reload the list. */
function useSave(onDone: () => Promise<void>) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function save(change: () => Promise<unknown>): Promise<boolean> {
    setBusy(true);
    setError(null);
    try {
      await change();
      await onDone();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { save, busy, error };
}

export default function Listings() {
  const { api } = useOutletContext<StaffContext>();
  const { data, error, refresh } = useLoad(() => api.get<{ projects: Project[] }>("/v1/staff/listings"), [api]);
  const [adding, setAdding] = useState(false);

  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <PageTitle title="Listings" hint="The assistant only offers what is listed here." />
        <div className="flex gap-2">
          <Link to="/staff/data" className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium hover:bg-slate-100">
            Upload a spreadsheet
          </Link>
          <Button onClick={() => setAdding(true)}>+ Add project</Button>
        </div>
      </div>

      <div className="space-y-4">
        {error && <Alert>{error}</Alert>}
        {adding && <ProjectForm onDone={refresh} onClose={() => setAdding(false)} />}
        {data?.projects.length === 0 && !adding && (
          <Empty>No homes yet. Add a project here, or upload a spreadsheet.</Empty>
        )}
        {data?.projects.map((p) => <ProjectCard key={p.id} project={p} onDone={refresh} />)}
      </div>
    </>
  );
}

function ProjectCard({ project: p, onDone }: { project: Project; onDone: () => Promise<void> }) {
  const { api } = useOutletContext<StaffContext>();
  const [editing, setEditing] = useState(false);
  const [addingHome, setAddingHome] = useState(false);
  const { save, busy, error } = useSave(onDone);
  const stale = p.units.filter((u) => u.stale).length;
  const available = p.units.filter((u) => u.status === "available").length;

  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-bold">{p.name}</h2>
          <p className="text-sm text-muted">
            {p.locality}, {p.city} · {available} of {p.units.length} available
          </p>
          <p className="text-xs text-slate-500">RERA: {p.rera_id ?? "not on file"}</p>
        </div>
        <div className="flex gap-2">
          <Button variant="ghost" onClick={() => setEditing(!editing)}>
            Edit details
          </Button>
          <Button variant="ghost" onClick={() => setAddingHome(!addingHome)}>
            + Add home
          </Button>
        </div>
      </div>

      {editing && <ProjectForm project={p} onDone={onDone} onClose={() => setEditing(false)} />}
      {addingHome && <HomeForm projectId={p.id} onDone={onDone} onClose={() => setAddingHome(false)} />}

      {stale > 0 && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <span>
            {stale} {stale === 1 ? "price has" : "prices have"} not been confirmed recently. Change any that are wrong,
            then confirm the rest.
          </span>
          <Button disabled={busy} onClick={() => void save(() => api.post(`/v1/staff/projects/${p.id}/confirm-prices`, {}))}>
            Prices are correct
          </Button>
        </div>
      )}
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}

      {p.units.length === 0 ? (
        <p className="mt-4 text-sm text-muted">No homes in this project yet.</p>
      ) : (
        <div className="mt-4 max-h-96 overflow-auto">
          <table className="w-full min-w-[36rem] text-left text-sm">
            <thead className="sticky top-0 bg-white text-xs text-slate-500">
              <tr>
                <th className="py-2 font-medium">Unit</th>
                <th className="font-medium">Size</th>
                <th className="font-medium">Floor</th>
                <th className="font-medium">Price</th>
                <th className="font-medium">Status</th>
                <th />
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {p.units.map((u) => (
                <HomeRow key={u.id} unit={u} onDone={onDone} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function HomeRow({ unit: u, onDone }: { unit: Unit; onDone: () => Promise<void> }) {
  const { api } = useOutletContext<StaffContext>();
  const [price, setPrice] = useState<string | null>(null);
  const { save, busy, error } = useSave(onDone);
  const change = (body: object) => save(() => api.post(`/v1/staff/units/${u.id}`, body));

  return (
    <tr>
      <td className="py-2 font-medium">{u.unit_no}</td>
      <td>
        {u.bhk} BHK · {u.carpet_sqft} sq ft
      </td>
      <td>{u.floor}</td>
      <td>
        {price === null ? (
          <>
            {inr(u.price_inr)}
            {u.stale && <span className="ml-1 text-xs text-amber-700">· old</span>}
          </>
        ) : (
          <form
            className="flex gap-1"
            onSubmit={async (e) => {
              e.preventDefault();
              if (await change({ price })) setPrice(null);
            }}
          >
            <input
              autoFocus
              value={price}
              onChange={(e) => setPrice(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setPrice(null)}
              placeholder="85L or 1.2 Cr"
              aria-label={`New price for ${u.unit_no}`}
              className="w-28 rounded-md border border-slate-300 px-2 py-1"
            />
            <button disabled={busy || !price.trim()} className="font-semibold text-accent disabled:opacity-40">
              Save
            </button>
          </form>
        )}
        {error && <p className="text-xs text-rose-700">{error}</p>}
      </td>
      <td>
        <Badge tone={TONE[u.status]}>{u.status === "held" ? "held for visit" : u.status}</Badge>
      </td>
      <td className="whitespace-nowrap text-right">
        <button className="px-2 text-muted underline hover:text-ink" onClick={() => setPrice(price === null ? "" : null)}>
          {price === null ? "Change price" : "Cancel"}
        </button>
        {u.status !== "held" && (
          <button
            disabled={busy}
            className="px-2 text-muted underline hover:text-ink"
            onClick={() => void change({ status: u.status === "sold" ? "available" : "sold" })}
          >
            {u.status === "sold" ? "Relist" : "Mark sold"}
          </button>
        )}
      </td>
    </tr>
  );
}

type FormProps = { onDone: () => Promise<void>; onClose: () => void };

function ProjectForm({ project, onDone, onClose }: FormProps & { project?: Project }) {
  const { api } = useOutletContext<StaffContext>();
  const [v, setV] = useState({
    name: project?.name ?? "",
    locality: project?.locality ?? "",
    city: project?.city ?? "",
    rera_id: project?.rera_id ?? "",
    possession_date: project?.possession_date ?? "",
  });
  const { save, busy, error } = useSave(onDone);
  const set = (key: keyof typeof v) => (e: React.ChangeEvent<HTMLInputElement>) => setV({ ...v, [key]: e.target.value });

  return (
    <form
      className="rise mt-3 rounded-lg border border-line bg-paper p-4"
      onSubmit={async (e) => {
        e.preventDefault();
        const body = { ...v, possession_date: v.possession_date || null };
        const path = project ? `/v1/staff/projects/${project.id}` : "/v1/staff/projects";
        if (await save(() => api.post(path, body))) onClose();
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {!project && (
          <Field label="Project name">
            <input required value={v.name} onChange={set("name")} className={inputClass} />
          </Field>
        )}
        <Field label="Locality">
          <input required value={v.locality} onChange={set("locality")} placeholder="Baner" className={inputClass} />
        </Field>
        <Field label="City">
          <input required value={v.city} onChange={set("city")} placeholder="Pune" className={inputClass} />
        </Field>
        <Field label="RERA number (optional)">
          <input value={v.rera_id} onChange={set("rera_id")} className={inputClass} />
        </Field>
        <Field label="Possession date (optional)">
          <input type="date" value={v.possession_date} onChange={set("possession_date")} className={inputClass} />
        </Field>
      </div>
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}
      <div className="mt-3 flex gap-2">
        <Button disabled={busy}>{project ? "Save" : "Add project"}</Button>
        <Button type="button" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

const BLANK_HOME = { unit_no: "", bhk: "2", carpet_sqft: "", floor: "", facing: "", price: "" };

function HomeForm({ projectId, onDone, onClose }: FormProps & { projectId: number }) {
  const { api } = useOutletContext<StaffContext>();
  const [v, setV] = useState(BLANK_HOME);
  const [added, setAdded] = useState<string | null>(null);
  const { save, busy, error } = useSave(onDone);
  const set = (key: keyof typeof v) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setV({ ...v, [key]: e.target.value });

  return (
    <form
      className="rise mt-3 rounded-lg border border-line bg-paper p-4"
      onSubmit={async (e) => {
        e.preventDefault();
        const body = { ...v, bhk: Number(v.bhk), carpet_sqft: Number(v.carpet_sqft), floor: Number(v.floor) };
        if (await save(() => api.post(`/v1/staff/projects/${projectId}/units`, body))) {
          setAdded(v.unit_no);
          // keep size and floor: the next home is usually similar
          setV({ ...v, unit_no: "", price: "" });
        }
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="Unit number">
          <input required value={v.unit_no} onChange={set("unit_no")} placeholder="A-101" className={inputClass} />
        </Field>
        <Field label="Bedrooms (BHK)">
          <select value={v.bhk} onChange={set("bhk")} className={inputClass}>
            {[1, 2, 3, 4, 5, 6].map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
        </Field>
        <Field label="Carpet area (sq ft)">
          <input required type="number" min={150} max={10000} value={v.carpet_sqft} onChange={set("carpet_sqft")} className={inputClass} />
        </Field>
        <Field label="Floor">
          <input required type="number" min={0} max={150} value={v.floor} onChange={set("floor")} className={inputClass} />
        </Field>
        <Field label="Facing (optional)">
          <select value={v.facing} onChange={set("facing")} className={inputClass}>
            <option value="">Not specified</option>
            {FACINGS.map((f) => (
              <option key={f}>{f}</option>
            ))}
          </select>
        </Field>
        <Field label="Price">
          <input required value={v.price} onChange={set("price")} placeholder="85L or 1.2 Cr" className={inputClass} />
        </Field>
      </div>
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button disabled={busy}>Add home</Button>
        <Button type="button" variant="ghost" onClick={onClose}>
          Done
        </Button>
        {added && <span className="text-sm text-ok">Added {added}.</span>}
      </div>
    </form>
  );
}
