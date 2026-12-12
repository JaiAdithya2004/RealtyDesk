"""Spending caps for model calls.

Every call's token use is priced and added to `app.llm_usage`. Before a call, the
day's and all-time totals are checked; over either cap the call is refused with
LLMError, which the graph already treats as "hand off to a person". Totals live in
the database, so restarts and extra server instances share one budget.

    python -m frontdesk.spend          # what has been spent

The figures are estimates from list prices; the provider's billing page is the truth.
Calls in flight at the same moment can overshoot a cap by a fraction of a cent.
"""

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from frontdesk.db.models import LlmUsage
from frontdesk.engine.llm import LLMError

log = logging.getLogger("frontdesk.spend")

# USD per million tokens: (input, output). Haiku's price assumes prompts under 100K tokens.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
UNKNOWN_PRICE = (10.00, 50.00)  # assume expensive, so a new model cannot slip past the cap


CACHE_WRITE, CACHE_READ = 1.25, 0.10  # price of cached input, relative to normal input


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0
) -> float:
    price_in, price_out = PRICES.get(model, UNKNOWN_PRICE)
    billed_in = input_tokens + cache_write * CACHE_WRITE + cache_read * CACHE_READ
    return (billed_in * price_in + output_tokens * price_out) / 1_000_000


class SpendMeter:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        daily_usd: float,
        total_usd: float,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = session_factory
        self.daily_usd, self.total_usd = daily_usd, total_usd
        self._clock = clock

    def _today(self) -> date:
        return self._clock().astimezone(UTC).date()

    def spent(self) -> tuple[float, float]:
        """(today, all time) in USD."""
        total = func.coalesce(func.sum(LlmUsage.cost_usd), 0)
        with self._sessions() as s:
            today = s.scalar(select(total).where(LlmUsage.day == self._today()))
            ever = s.scalar(select(total))
        return float(today), float(ever)

    def check(self) -> None:
        """Raise LLMError if no more may be spent. Fails closed if spend is unknown."""
        try:
            today, ever = self.spent()
        except Exception as e:
            log.error("cannot read model spend, refusing the call: %s", type(e).__name__)
            raise LLMError("spend tracking unavailable") from e
        if ever >= self.total_usd:
            log.error("total model budget reached: $%.2f of $%.2f", ever, self.total_usd)
            raise LLMError("total model budget reached")
        if today >= self.daily_usd:
            log.warning("daily model budget reached: $%.2f of $%.2f", today, self.daily_usd)
            raise LLMError("daily model budget reached")

    def record(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        *,
        cache_write: int = 0,
        cache_read: int = 0,
    ) -> None:
        row = {
            "day": self._today(),
            "model": model,
            "calls": 1,
            "input_tokens": input_tokens + cache_write + cache_read,
            "output_tokens": output_tokens,
            "cost_usd": cost_usd(model, input_tokens, output_tokens, cache_write, cache_read),
        }
        stmt = insert(LlmUsage).values(**row)
        added = ("calls", "input_tokens", "output_tokens", "cost_usd")
        stmt = stmt.on_conflict_do_update(
            index_elements=["day", "model"],
            set_={c: getattr(LlmUsage, c) + stmt.excluded[c] for c in added},
        )
        try:
            with self._sessions() as s:
                s.execute(stmt)
                s.commit()
        except Exception:
            log.error("could not record model spend", exc_info=True)


def main() -> None:
    from frontdesk.config import get_settings
    from frontdesk.db.session import make_engine

    cfg = get_settings()
    db = make_engine()
    meter = SpendMeter(lambda: Session(db), cfg.llm_daily_budget_usd, cfg.llm_total_budget_usd)
    today, ever = meter.spent()
    print(f"today:    ${today:.4f} of ${meter.daily_usd:.2f}")
    print(f"all time: ${ever:.4f} of ${meter.total_usd:.2f}")


if __name__ == "__main__":
    main()
