"""Typed HTTP clients for the API. Both UIs use these and nothing else: no UI
imports the engine or the database, so they could be hosted anywhere."""

from typing import Any

import httpx


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after

    def friendly(self) -> str:
        if self.status == 429:
            return f"Too many requests. Try again in {self.retry_after or 'a few'} seconds."
        if self.status == 0:
            return "Cannot reach the server. Is the API running?"
        return self.message


class _Client:
    def __init__(
        self,
        base_url: str,
        headers: dict[str, str],
        http: httpx.Client | None = None,
        timeout: float = 90.0,
    ) -> None:
        self._http = http or httpx.Client(base_url=base_url, timeout=timeout)
        self._headers = headers

    def _call(self, method: str, path: str, **kw: Any) -> dict:
        try:
            r = self._http.request(method, path, headers=self._headers, **kw)
        except httpx.TransportError as e:
            raise ApiError(
                0, "unreachable", f"Cannot reach the server: {type(e).__name__}"
            ) from None
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
            except Exception:
                err = {"code": "http_error", "message": f"HTTP {r.status_code}"}
            ra = r.headers.get("retry-after")
            raise ApiError(
                r.status_code,
                err.get("code", "http_error"),
                err.get("message", ""),
                int(ra) if ra and ra.isdigit() else None,
            )
        return r.json()


class BuyerClient(_Client):
    def __init__(self, base_url: str, site_key: str, http: httpx.Client | None = None):
        super().__init__(base_url, {"X-Site-Key": site_key}, http)

    def send(self, conv_id: str, message: str) -> dict:
        return self._call("POST", "/v1/chat", json={"conv_id": conv_id, "message": message})

    def messages(self, conv_id: str, after: int = 0) -> dict:
        return self._call("GET", f"/v1/chat/{conv_id}/messages", params={"after": after})


class StaffClient(_Client):
    def __init__(self, base_url: str, token: str, http: httpx.Client | None = None):
        super().__init__(base_url, {"Authorization": f"Bearer {token.strip()}"}, http)

    def me(self) -> dict:
        return self._call("GET", "/v1/staff/me")

    def leads(self, status: str | None = None) -> list[dict]:
        params = {"status": status} if status else None
        return self._call("GET", "/v1/staff/leads", params=params)["leads"]

    def lead(self, lead_id: int) -> dict:
        return self._call("GET", f"/v1/staff/leads/{lead_id}")

    def lead_messages(self, lead_id: int) -> list[dict]:
        return self._call("GET", f"/v1/staff/leads/{lead_id}/messages")["messages"]

    def make_brief(self, lead_id: int) -> dict:
        return self._call("POST", f"/v1/staff/leads/{lead_id}/brief")

    def handoffs(self, status: str = "open") -> list[dict]:
        return self._call("GET", "/v1/staff/handoffs", params={"status": status})["handoffs"]

    def resolve_handoff(self, handoff_id: int) -> dict:
        return self._call("POST", f"/v1/staff/handoffs/{handoff_id}/resolve")

    def approvals(self) -> list[dict]:
        return self._call("GET", "/v1/staff/approvals")["approvals"]

    def decide(self, visit_id: int, approved: bool, note: str | None = None) -> dict:
        return self._call(
            "POST",
            f"/v1/staff/approvals/{visit_id}",
            json={"approved": approved, "note": note or None},
        )

    def guard_events(self, limit: int = 50) -> list[dict]:
        return self._call("GET", "/v1/staff/guard-events", params={"limit": limit})["events"]
