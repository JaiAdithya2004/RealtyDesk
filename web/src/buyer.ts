/** The signed-in buyer, kept in this browser until they sign out. */
import { useSyncExternalStore } from "react";
import { visitorApi } from "./api";

export type Buyer = { token: string; name: string; email: string };

const KEY = "buyer";
const listeners = new Set<() => void>();

function read(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

let cached: { raw: string | null; buyer: Buyer | null } = { raw: null, buyer: null };

function current(): Buyer | null {
  const raw = read();
  if (raw !== cached.raw) {
    let buyer: Buyer | null = null;
    try {
      buyer = JSON.parse(raw ?? "null");
    } catch {
      // unreadable value: treat as signed out
    }
    cached = { raw, buyer };
  }
  return cached.buyer;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

export const useBuyer = () => useSyncExternalStore(subscribe, current);

export function saveBuyer(buyer: Buyer) {
  localStorage.setItem(KEY, JSON.stringify(buyer));
  listeners.forEach((l) => l());
}

export function clearBuyer() {
  localStorage.removeItem(KEY);
  listeners.forEach((l) => l());
}

export async function signOut() {
  const buyer = current();
  clearBuyer();
  if (buyer) await visitorApi(buyer.token).post("/v1/buyers/logout", {}).catch(() => {});
}
