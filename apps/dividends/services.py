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


# --- Real-data cabinet and forecast (step 2, final piece) ---

# Guest demo portfolio: real directory securities, fixed set and
# default quantities. Guests change quantities in the session;
# adding own tickers starts after registration.
DEMO_PORTFOLIO = [
    ("TD", "TSX", 50), ("RY", "TSX", 40), ("NA", "TSX", 30),
    ("FTS", "TSX", 60), ("BMO", "TSX", 25), ("TRP", "TSX", 45),
    ("GWO", "TSX", 35), ("FTT", "TSX", 20), ("TQCD", "TSX", 300),
    ("VDY", "TSX", 100),
]


def demo_securities():
    """Demo securities in portfolio order, skipping any the
    directory does not have yet."""
    found = {
        (s.symbol, s.exchange): s
        for s in Security.objects.filter(
            symbol__in=[d[0] for d in DEMO_PORTFOLIO], exchange="TSX")
    }
    return [(found[(sym, exch)], qty)
            for sym, exch, qty in DEMO_PORTFOLIO
            if (sym, exch) in found]


def merge_demo_positions(user):
    """Move positions on old demo rows (TD.TO, no exchange) onto
    the real directory securities, preserving quantities, then
    delete the demo rows. Idempotent; runs on cabinet open."""
    demo_rows = Position.objects.filter(
        user=user, security__exchange="").select_related("security")
    for pos in demo_rows:
        symbol = pos.security.symbol.replace(".TO", "")
        real = Security.objects.filter(
            symbol=symbol, exchange="TSX").first()
        if real is None:
            continue
        demo_security = pos.security
        existing = Position.objects.filter(
            user=user, security=real).first()
        if existing:
            existing.quantity += pos.quantity
            existing.save(update_fields=["quantity"])
            pos.delete()
        else:
            pos.security = real
            pos.save(update_fields=["security"])
        if not demo_security.positions.exists():
            demo_security.delete()


def annual_dividend_per_share(security, today=None):
    """Payouts of the last twelve months, per share."""
    today = today or timezone.localdate()
    year_ago = today.replace(year=today.year - 1)
    from decimal import Decimal
    return sum(
        (p.amount for p in security.payouts.all()
         if year_ago < p.ex_date <= today),
        start=Decimal("0"))


def estimate_payouts(security, months, today=None):
    """Future payouts for the forecast: declared rows first
    (green), then estimated ones (yellow) from the history
    pattern: frequency from recent ex-date gaps, amount the
    last payout (or the yearly average when amounts vary),
    pay date shifted by the typical ex-to-pay lag.

    Returns [{date (pay date), ex_date, amount_per_share,
    status}] within the horizon, sorted by date."""
    from calendar import monthrange
    from decimal import Decimal
    from statistics import median

    today = today or timezone.localdate()
    horizon_end = today + timedelta(days=months * 31)
    history = [p for p in security.payouts.all()
               if p.ex_date <= today]
    declared = [p for p in security.payouts.all()
                if p.ex_date > today and p.status == "declared"]
    result = [{
        "date": p.pay_date or p.ex_date, "ex_date": p.ex_date,
        "amount_per_share": p.amount, "status": "declared",
    } for p in declared if (p.pay_date or p.ex_date) <= horizon_end]
    if len(history) < 2:
        return sorted(result, key=lambda x: x["date"])

    history.sort(key=lambda p: p.ex_date)
    recent = history[-8:]
    gaps = [(b.ex_date - a.ex_date).days
            for a, b in zip(recent, recent[1:])]
    gap_days = median(gaps)
    if gap_days < 45:      # monthly (28-35 day gaps)
        step_months = 1
    elif gap_days < 75:    # bimonthly, rare
        step_months = 2
    elif gap_days < 150:   # quarterly
        step_months = 3
    elif gap_days < 270:   # semiannual
        step_months = 6
    else:
        step_months = 12

    amounts = [p.amount for p in recent]
    if max(amounts) > min(amounts) * Decimal("1.3"):
        # Varying amounts (ETF distributions): yearly average.
        amount = annual_dividend_per_share(security, today) / (
            Decimal(12) / step_months)
    else:
        amount = history[-1].amount

    lags = [(p.pay_date - p.ex_date).days for p in recent
            if p.pay_date]
    # No pay dates in the chart feed: ETFs pay about a week
    # after ex-date, stocks about three weeks.
    default_lag = 8 if security.security_type == "etf" else 21
    lag = int(median(lags)) if lags else default_lag

    def add_months(d, n):
        total = d.year * 12 + (d.month - 1) + n
        year, month = total // 12, total % 12 + 1
        return date(year, month,
                    min(d.day, monthrange(year, month)[1]))

    declared_ex = {p.ex_date for p in declared}
    # Start one step before the last ex-date so a payout whose
    # ex-date already passed but pay date is still ahead
    # (TQCD ex Dec 31, pay Jan 8) is not skipped.
    ex = add_months(history[-1].ex_date, -step_months)
    while True:
        ex = add_months(ex, step_months)
        pay = ex + timedelta(days=lag)
        if pay > horizon_end and ex > today:
            break
        if pay < today:
            continue
        if any(abs((ex - d).days) < 20 for d in declared_ex):
            continue  # declared row already covers this slot
        result.append({
            "date": pay, "ex_date": ex,
            "amount_per_share": amount, "status": "estimated",
        })
    return sorted(result, key=lambda x: x["date"])


def next_payout(security, today=None):
    """Nearest future payout, declared or estimated, or None."""
    upcoming = estimate_payouts(security, 13, today)
    today = today or timezone.localdate()
    for payout in upcoming:
        if payout["date"] >= today:
            return payout
    return None


def usd_cad_rate():
    """USD/CAD rate with its date, cached for a day.

    Returns (rate, rate_date) or (None, None) when the provider
    is unreachable; the cabinet then shows native currencies
    and says the rate is unavailable instead of inventing one.
    """
    from decimal import Decimal

    from django.core.cache import cache
    cached = cache.get("usd_cad_rate")
    if cached:
        return cached
    try:
        import requests
        response = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            "USDCAD=X",
            params={"range": "5d", "interval": "1d"},
            headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        response.raise_for_status()
        meta = response.json()["chart"]["result"][0]["meta"]
        from datetime import datetime, timezone as dt_timezone
        rate = Decimal(str(meta["regularMarketPrice"]))
        from zoneinfo import ZoneInfo
        rate_date = datetime.fromtimestamp(
            meta["regularMarketTime"], tz=dt_timezone.utc).astimezone(
            ZoneInfo("America/Edmonton")).date()
    except Exception:
        return None, None
    cache.set("usd_cad_rate", (rate, rate_date), 60 * 60 * 12)
    return rate, rate_date


def convert(amount, from_currency, to_currency, rate):
    """Convert between CAD and USD at the USD/CAD rate."""
    if amount is None or from_currency == to_currency or rate is None:
        return amount
    if from_currency == "USD" and to_currency == "CAD":
        return amount * rate
    if from_currency == "CAD" and to_currency == "USD":
        return amount / rate
    return amount
