"""Orders: places an order through checkout."""
from checkout import checkout_total


def place_order(price_cents: int, pct: int, rate_bp: int) -> dict:
    total = checkout_total(price_cents, pct, rate_bp)
    return {"total_cents": total, "status": "placed"}
