export const API_URL = (import.meta.env.VITE_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, headers: Record<string, string>, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_URL + path, {
      method: body === undefined ? "GET" : "POST",
      headers: body === undefined ? headers : { ...headers, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "network", "Cannot reach the server. It may be waking up; try again in a few seconds.");
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const e = data?.error;
    throw new ApiError(res.status, e?.code ?? "http_error", e?.message ?? `Request failed (${res.status}).`);
  }
  return data as T;
}

/** Fetch a file with the login header and hand it to the browser as a download. */
async function download(path: string, headers: Record<string, string>): Promise<void> {
  let res: Response;
  try {
    res = await fetch(API_URL + path, { headers });
  } catch {
    throw new ApiError(0, "network", "Cannot reach the server. It may be waking up; try again in a few seconds.");
  }
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new ApiError(res.status, data?.error?.code ?? "http_error", data?.error?.message ?? `Download failed (${res.status}).`);
  }
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "")?.[1] ?? "download.csv";
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

function client(headers: Record<string, string>) {
  return {
    get: <T>(path: string) => request<T>(path, headers),
    post: <T>(path: string, body: unknown) => request<T>(path, headers, body),
    download: (path: string) => download(path, headers),
  };
}

/** Browsing the directory. A signed-in buyer sees more. */
export const visitorApi = (buyerToken?: string) => client(buyerToken ? { "X-Buyer-Token": buyerToken } : {});
export const buyerApi = (siteKey: string) => client({ "X-Site-Key": siteKey });
/** A buyer who picked a listed company from the directory. */
export const companyApi = (id: string, buyerToken: string) =>
  client({ "X-Company": id, "X-Buyer-Token": buyerToken });
export const staffApi = (token: string) => client({ Authorization: `Bearer ${token}` });
export type StaffApi = ReturnType<typeof staffApi>;
