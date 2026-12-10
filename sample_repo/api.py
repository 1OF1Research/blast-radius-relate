"""API surface: the HTTP handler an agent would be asked to change last."""
from orders import place_order


def handle_create_order(price_cents: int, pct: int, rate_bp: int) -> dict:
    # Three hops from the pricing core — a dependent no text
    # search of this file for that function's name would find.
    return place_order(price_cents, pct, rate_bp)
