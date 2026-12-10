"""Pricing core of the sample shop application."""


def discount(price_cents: int, pct: int) -> int:
    """Return the discounted price in cents."""
    if pct < 0 or pct > 90:
        raise ValueError("discount percent out of range")
    return price_cents - (price_cents * pct // 100)


def tax(price_cents: int, rate_bp: int) -> int:
    """Return price plus tax, rate in basis points."""
    return price_cents + (price_cents * rate_bp // 10000)
