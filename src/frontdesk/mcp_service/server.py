"""MCP server: the same read-only tools, for any MCP client (Claude Desktop, Claude Code,
an IDE, another agent).

Security model
  * The tenant is NEVER a tool argument. HTTP: a bearer token (a staff token) is verified
    server-side and maps to exactly one tenant. stdio: the local process is started with
    MCP_TOKEN, verified once at startup.
  * Only read-only tools are exposed. Each call also runs inside a READ ONLY database
    transaction that is always rolled back, so a bug cannot turn a read into a write.
  * Tool results are the same ToolResult JSON the agent sees: prices only from live tables,
    knowledge passages with money masked, "not on file" instead of invented RERA ids.
  * Calls are rate limited per token.

Tools: search_units, get_unit_fact, find_slots, get_project_details, search_knowledge_base.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from frontdesk.api.ratelimit import RateLimiter, SlidingWindowLimiter
from frontdesk.db.models import StaffUser
from frontdesk.tools.knowledge import search_knowledge_base
from frontdesk.tools.projects import get_project_details
from frontdesk.tools.recommend import recommend_units
from frontdesk.tools.units import get_unit_fact, search_units
from frontdesk.tools.visits import find_slots

SCOPE = "frontdesk:read"
READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
INSTRUCTIONS = (
    "Real-estate front desk data for one developer. Prices, availability and RERA numbers come "
    "from live tables: quote them exactly and never estimate. Knowledge passages never contain "
    "prices; use search_units for those. If a result says stale or answerable=false, say so."
)


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    staff_id: str
    token_hash: str


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def lookup_principal(factory: Callable[[], Session], token: str) -> Principal | None:
    with factory() as s:
        u = s.scalars(select(StaffUser).where(StaffUser.token_hash == _sha(token.strip()))).first()
        if u is None or not u.active:
            return None
        return Principal(u.tenant_id, u.staff_id, u.token_hash)


class StaffTokenVerifier:
    """Maps a bearer token to a tenant. The staff table is the single source of identity."""

    def __init__(self, factory: Callable[[], Session]) -> None:
        self._factory = factory

    async def verify_token(self, token: str) -> AccessToken | None:
        p = await anyio.to_thread.run_sync(lookup_principal, self._factory, token)
        if p is None:
            return None
        return AccessToken(
            token=token,
            client_id=p.staff_id,
            scopes=[SCOPE],
            claims={"tenant_id": p.tenant_id, "staff_id": p.staff_id, "token_hash": p.token_hash},
        )


class ToolDenied(ToolError):
    """Surfaced to the MCP client as a tool error."""


def build_server(
    factory: Callable[[], Session],
    clock: Callable[[], datetime],
    *,
    embedder: Any = None,
    reranker: Any = None,
    limiter: RateLimiter | None = None,
    rate_per_minute: int = 120,
    local_principal: Principal | None = None,
    resource_url: str = "http://localhost:8765/mcp",
) -> MCPServer:
    """`local_principal` is for stdio only (a trusted local process whose token was verified at
    startup). Leave it None for HTTP: every request must then carry a valid bearer token."""
    limiter = limiter or SlidingWindowLimiter()
    http = local_principal is None
    server = MCPServer(
        "frontdesk",
        instructions=INSTRUCTIONS,
        token_verifier=StaffTokenVerifier(factory) if http else None,
        auth=(
            AuthSettings(
                issuer_url="http://localhost",  # no OAuth server: static bearer tokens only
                resource_server_url=resource_url,
                required_scopes=[SCOPE],
                validate_token_resource=False,
            )
            if http
            else None
        ),
    )

    def principal() -> Principal:
        tok = get_access_token()
        if tok is not None and tok.claims:
            c = tok.claims
            p = Principal(c["tenant_id"], c["staff_id"], c["token_hash"])
        elif local_principal is not None:
            p = local_principal
        else:
            raise ToolDenied("authentication required")
        ok, retry = limiter.hit(f"mcp:{p.token_hash}", rate_per_minute)
        if not ok:
            raise ToolDenied(f"rate limited, retry in {retry}s")
        return p

    def run_read_only(p: Principal, fn: Callable, **kw: Any) -> dict:
        with factory() as s:
            s.execute(text("SET TRANSACTION READ ONLY"))  # first statement: the DB refuses writes
            try:
                res = fn(db=s, tenant_id=p.tenant_id, now=clock(), **kw)
            finally:
                s.rollback()  # never commit anything from this server
        return res.model_dump(mode="json")

    async def call(fn: Callable, **kw: Any) -> dict:
        p = principal()
        return await anyio.to_thread.run_sync(lambda: run_read_only(p, fn, **kw))

    @server.tool(name="search_units", annotations=READ_ONLY)
    async def search_units_tool(
        city: str | None = None,
        locality: str | None = None,
        project_name: str | None = None,
        bhk: Annotated[int | None, Field(ge=1, le=6)] = None,
        min_price_inr: Annotated[int | None, Field(gt=0)] = None,
        max_price_inr: Annotated[int | None, Field(gt=0)] = None,
        limit: Annotated[int, Field(ge=1, le=10)] = 5,
    ) -> dict:
        """Search available units by city, locality, project, BHK and budget (INR), cheapest first."""
        return await call(
            search_units, city=city, locality=locality, project_name=project_name, bhk=bhk,
            min_price_inr=min_price_inr, max_price_inr=max_price_inr, limit=limit,
        )  # fmt: skip

    @server.tool(name="get_unit_fact", annotations=READ_ONLY)
    async def get_unit_fact_tool(unit_id: int, field: str) -> dict:
        """One fact (price_inr, status, carpet_sqft, floor, facing, rera_id, possession_date, ...) about a unit, with its as-of time."""
        return await call(get_unit_fact, unit_id=unit_id, field=field)

    @server.tool(name="find_slots", annotations=READ_ONLY)
    async def find_slots_tool(
        project_id: int | None = None,
        project_name: str | None = None,
        from_date: date | None = None,
        days: Annotated[int, Field(ge=1, le=30)] = 7,
        limit: Annotated[int, Field(ge=1, le=12)] = 6,
    ) -> dict:
        """Free site-visit slots for a project, earliest first. Does not hold or book anything."""
        return await call(
            find_slots, project_id=project_id, project_name=project_name, from_date=from_date,
            days=days, limit=limit,
        )  # fmt: skip

    @server.tool(name="recommend_units", annotations=READ_ONLY)
    async def recommend_units_tool(
        budget_min_inr: Annotated[int | None, Field(gt=0)] = None,
        budget_max_inr: Annotated[int | None, Field(gt=0)] = None,
        bhk: Annotated[int | None, Field(ge=1, le=6)] = None,
        locality: str | None = None,
        min_sqft: Annotated[int | None, Field(gt=0)] = None,
        possession_by: date | None = None,
        limit: Annotated[int, Field(ge=1, le=10)] = 5,
    ) -> dict:
        """Rank available units by fit to the stated budget, BHK, locality, size and possession, with match % and reasons."""
        return await call(
            recommend_units, budget_min_inr=budget_min_inr, budget_max_inr=budget_max_inr,
            bhk=bhk, locality=locality, min_sqft=min_sqft, possession_by=possession_by, limit=limit,
        )  # fmt: skip

    @server.tool(name="get_project_details", annotations=READ_ONLY)
    async def get_project_details_tool(
        project_id: int | None = None, project_name: str | None = None
    ) -> dict:
        """Project facts (city, locality, RERA registration number or 'not on file', possession date) and available configurations with price ranges."""
        return await call(get_project_details, project_id=project_id, project_name=project_name)

    @server.tool(name="search_knowledge_base", annotations=READ_ONLY)
    async def search_knowledge_base_tool(
        query: Annotated[str, Field(min_length=2, max_length=300)],
        project_name: str | None = None,
        limit: Annotated[int, Field(ge=1, le=6)] = 4,
    ) -> dict:
        """Cited passages from brochures, FAQs and process guides. Prices are masked; answerable=false means nothing relevant was found."""
        return await call(
            search_knowledge_base, query=query, project_name=project_name, limit=limit,
            embedder=embedder, reranker=reranker,
        )  # fmt: skip

    return server
