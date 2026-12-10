import { Link } from "react-router-dom";

export default function Home() {
  return (
    <main className="mx-auto flex min-h-screen max-w-2xl flex-col justify-center px-6">
      <p className="text-sm font-medium text-indigo-600">Real-estate front desk</p>
      <h1 className="mt-2 text-4xl font-semibold tracking-tight">An AI receptionist that never makes up a price.</h1>
      <p className="mt-4 text-slate-600">
        Answers buyers in English and Hinglish from a firm's own inventory and brochures, captures leads, and books site
        visits only after a person approves them.
      </p>
      <div className="mt-8">
        <Link to="/staff" className="rounded-lg bg-indigo-600 px-5 py-2.5 text-sm font-medium text-white hover:bg-indigo-500">
          Staff sign in
        </Link>
      </div>
      <p className="mt-6 text-sm text-slate-500">
        Buyers open their firm's chat link: <code className="rounded bg-slate-200 px-1">/chat/&lt;site key&gt;</code>
      </p>
    </main>
  );
}
