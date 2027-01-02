"""Service layer: all portfolio logic lives here.

Views and, later, the client API call these functions; they do
not touch models or providers directly. Providers only fetch
from outside sources. This layer decides when data is stale,
which provider to try, and what to write to the database.
"""
from datetime import date, timedelta

from django.utils import timezone

from .models import Position, Security
from .providers import import_security_data


def security_needs_refresh(security, today=None):
    """A security is stale when it was not checked today, or a
    field the cabinet needs is still empty: no price, no payout
    history, or no future payout for a payer."""
    from django.utils import timezone as dj_timezone
    today = today or dj_timezone.localdate()
    if security.last_price is None:
        return True
    if security.dividends_checked_at is None:
        return True
    checked_local = dj_timezone.localtime(
        security.dividends_checked_at).date()
    if checked_local < today:
        return True
    if not security.payouts.exists():
        return True
    # Missing future payout alone does not make it stale within
    # the same day: ETFs never have one from this provider, and
    # re-asking on every cabinet open only hammers the source.
    return False


def refresh_security(security):
    """Refresh one security through the provider chain.

    Today the chain has one provider, yfinance. Next providers
    and the agent task queue join here, in order, each tried
    only when the previous one failed.
    """
    return import_security_data(security)


def add_security_to_portfolio(user, security):
    """Add a directory security with quantity 1 and make sure
    its data is loaded and fresh. Returns (position, created)."""
    position, created = Position.objects.get_or_create(
        user=user, security=security, defaults={"quantity": 1})
    if created and security_needs_refresh(security):
        refresh_security(security)
    return position, created


def refresh_stale_positions(user, limit=5, background=True):
    """Start lazy refresh without blocking the page render."""
    if background:
        import threading
        threading.Thread(
            target=_refresh_stale_positions,
            args=(user, limit), daemon=True).start()
        return 0
    return _refresh_stale_positions(user, limit)


def _refresh_stale_positions(user, limit=5):
    """Lazy refresh on cabinet open: refresh stale securities in
    the user's portfolio, a few at a time so the page does not
    hang on a slow provider. The cabinet renders with the data
    it has and honest price dates; refreshed rows show on the
    next open. Returns how many were refreshed."""
    refreshed = 0
    try:
        return _refresh_stale_inner(user, limit)
    except Exception:
        # Background refresh must never break the page or print
        # tracebacks: locked test database, provider outage, ...
        # The next cabinet open tries again.
        from django.db import connections
        connections.close_all()
        return 0


def _refresh_stale_inner(user, limit=5):
    refreshed = 0
    positions = (
        Position.objects.filter(user=user)
        .exclude(security__exchange="")
        .select_related("security")
        .order_by("id")
    )
    for position in positions:
        if refreshed >= limit:
            break
        if security_needs_refresh(position.security):
            if refresh_security(position.security):
                refreshed += 1
    return refreshed


def set_position_quantity(user, security_id, quantity):
    """Set quantity for a directory position; zero removes it."""
    quantity = max(0, min(quantity, 1_000_000))
    if quantity == 0:
        Position.objects.filter(
            user=user, security_id=security_id).delete()
    else:
        Position.objects.filter(
            user=user, security_id=security_id).update(quantity=quantity)
