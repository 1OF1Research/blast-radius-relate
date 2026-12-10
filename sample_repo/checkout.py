"""Checkout: builds an order total from the pricing core."""
from pricing import discount, tax


def checkout_total(price_cents: int, pct: int, rate_bp: int) -> int:
    return tax(discount(price_cents, pct), rate_bp)
