import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { dateTime, label } from "../../format";
import { Alert, Badge, Button, Card, Empty, PageTitle, useLoad } from "../../ui";
import type { StaffContext } from "./Shell";

type Project = {
  id: number;
  name: string;
  locality: string;
  city: string;
  rera_id: string | null;
  data_source: string;
  as_of: string;
  units: number;
  available: number;
};
type Doc = { slug: string; title: string; project: string | null; chunks: number; updated_at: string };
type Report = {
  rows_read: number;
  units: number;
  errors: number;
  warnings: number;
  issues: { line: number; level: string; field: string; message: string }[];
  applied: Record<string, number> | null;
};
type DocReport = {
  title: string;
  sections: number;
  warnings: string[];
  prices_masked: number;
  indexed: Record<string, number> | null;
};
type Upload = { filename: string; content_base64: string };

const SOURCES = ["brochure", "partner_feed", "rera_public", "sample_illustrative"];

function toBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",")[1] ?? "");
    r.onerror = () => reject(new Error("Could not read the file."));
    r.readAsDataURL(file);
  });
}

export default function Data() {
  const { api } = useOutletContext<StaffContext>();
  const projects = useLoad(() => api.get<{ projects: Project[] }>("/v1/staff/inventory"), [api]);
  const docs = useLoad(() => api.get<{ documents: Doc[] }>("/v1/staff/documents"), [api]);
  return (
    <>
      <PageTitle title="Your data" hint="Files are checked first. Nothing changes until you confirm." />
      <div className="grid gap-4 xl:grid-cols-2">
        <InventoryUpload onDone={projects.refresh} />
        <DocumentUpload onDone={docs.refresh} />
      </div>

      <h2 className="mb-2 mt-8 font-semibold">Projects</h2>
      {projects.error && <Alert>{projects.error}</Alert>}
      {projects.data?.projects.length === 0 && <Empty>No projects yet. Upload an inventory CSV.</Empty>}
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {projects.data?.projects.map((p) => (
          <Card key={p.id}>
            <p className="font-medium">{p.name}</p>
            <p className="text-sm text-slate-600">
              {p.locality}, {p.city}
            </p>
            <p className="mt-1 text-sm">
              {p.available} available of {p.units} units
            </p>
            <p className="mt-1 text-xs text-slate-500">
              RERA: {p.rera_id ?? "not on file"} · updated {dateTime(p.as_of)}
            </p>
            <div className="mt-2">
              <Badge tone={p.data_source === "sample_illustrative" ? "amber" : "slate"}>{label(p.data_source)}</Badge>
            </div>
          </Card>
        ))}
      </div>

      <h2 className="mb-2 mt-8 font-semibold">Documents</h2>
      {docs.error && <Alert>{docs.error}</Alert>}
      {docs.data?.documents.length === 0 && <Empty>No documents indexed yet.</Empty>}
      <ul className="space-y-2">
        {docs.data?.documents.map((d) => (
          <li key={d.slug} className="rounded-xl border border-slate-200 bg-white px-4 py-2 text-sm">
            <span className="font-medium">{d.title}</span>
            <span className="text-slate-500">
              {" "}
              · {d.project ?? "all projects"} · {d.chunks} passages · {dateTime(d.updated_at)}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

function InventoryUpload({ onDone }: { onDone: () => Promise<void> }) {
  const { api } = useOutletContext<StaffContext>();
  const [csv, setCsv] = useState<string | null>(null);
  const [source, setSource] = useState("brochure");
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(text: string, apply: boolean, src = source) {
    setBusy(true);
    setError(null);
    try {
      setReport(await api.post<Report>("/v1/staff/inventory/import", { csv: text, apply, source: src }));
      if (apply) await onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <h2 className="font-medium">Inventory (CSV)</h2>
      <p className="mt-1 text-xs text-slate-500">
        Columns: project_name, city, locality, unit_no, bhk, carpet_sqft, floor, price_inr. Optional: rera_id,
        possession_date, facing, status, data_source.
      </p>
      <label className="mt-3 block text-sm">
        Source for rows that don't say
        <select
          value={source}
          onChange={(e) => {
            setSource(e.target.value);
            if (csv) void run(csv, false, e.target.value);
          }}
          className="ml-2 rounded-md border border-slate-300 px-2 py-1"
        >
          {SOURCES.map((s) => (
            <option key={s} value={s}>
              {label(s)}
            </option>
          ))}
        </select>
      </label>
      <input
        type="file"
        accept=".csv,text/csv"
        aria-label="Inventory CSV file"
        className="mt-3 block w-full text-sm"
        onChange={async (e) => {
          const f = e.target.files?.[0];
          if (!f) return;
          const text = await f.text();
          setCsv(text);
          await run(text, false);
        }}
      />
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}
      {report && (
        <div className="mt-3 space-y-2 text-sm">
          <p>
            {report.rows_read} rows · {report.units} valid units ·{" "}
            <b className={report.errors ? "text-rose-700" : ""}>{report.errors} errors</b> · {report.warnings} warnings
          </p>
          {report.issues.length > 0 && (
            <ul className="max-h-48 space-y-1 overflow-y-auto rounded-lg bg-slate-50 p-2 text-xs">
              {report.issues.map((i, n) => (
                <li key={n} className={i.level === "error" ? "text-rose-700" : "text-amber-800"}>
                  {i.line ? `Line ${i.line}` : "File"} · {i.field}: {i.message}
                </li>
              ))}
            </ul>
          )}
          {report.applied ? (
            <Alert tone="green">
              Imported: {report.applied.units_created} new, {report.applied.units_updated} changed units.
            </Alert>
          ) : (
            <Button disabled={busy || report.errors > 0 || !csv} onClick={() => csv && void run(csv, true)}>
              {report.errors ? "Fix errors to import" : "Import"}
            </Button>
          )}
        </div>
      )}
    </Card>
  );
}

function DocumentUpload({ onDone }: { onDone: () => Promise<void> }) {
  const { api } = useOutletContext<StaffContext>();
  const [file, setFile] = useState<Upload | null>(null);
  const [project, setProject] = useState("");
  const [report, setReport] = useState<DocReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(f: Upload, apply: boolean) {
    setBusy(true);
    setError(null);
    try {
      setReport(await api.post<DocReport>("/v1/staff/documents", { ...f, project: project.trim() || null, apply }));
      if (apply) await onDone();
    } catch (e) {
      setError((e as Error).message);
      if (!apply) setReport(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <h2 className="font-medium">Brochures and FAQs</h2>
      <p className="mt-1 text-xs text-slate-500">
        PDF, Markdown or text, up to 5 MB. Prices inside documents are hidden from answers.
      </p>
      <input
        value={project}
        onChange={(e) => setProject(e.target.value)}
        placeholder="Project name (optional)"
        aria-label="Project name"
        className="mt-3 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
      />
      <input
        type="file"
        accept=".pdf,.md,.txt"
        aria-label="Document file"
        className="mt-3 block w-full text-sm"
        onChange={async (e) => {
          const f = e.target.files?.[0];
          if (!f) return;
          if (f.size > 5_000_000) return setError("Files are limited to 5 MB.");
          const next = { filename: f.name, content_base64: await toBase64(f) };
          setFile(next);
          await run(next, false);
        }}
      />
      {error && (
        <div className="mt-3">
          <Alert>{error}</Alert>
        </div>
      )}
      {report && (
        <div className="mt-3 space-y-2 text-sm">
          <p>
            <b>{report.title}</b> · {report.sections} sections
            {report.prices_masked ? ` · ${report.prices_masked} prices will be hidden` : ""}
          </p>
          {report.warnings.map((w) => (
            <Alert key={w} tone="amber">
              {w}
            </Alert>
          ))}
          {report.indexed ? (
            <Alert tone="green">Added to the assistant's knowledge.</Alert>
          ) : (
            <Button disabled={busy || !file} onClick={() => file && void run(file, true)}>
              {busy ? "Adding…" : "Add to knowledge"}
            </Button>
          )}
        </div>
      )}
    </Card>
  );
}
