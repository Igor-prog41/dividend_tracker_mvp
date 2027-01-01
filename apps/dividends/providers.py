"""Outbound provider adapters.

One adapter per provider; every adapter returns the same plain
dict and the recording code below writes it through one path.
yfinance is a temporary development source: unofficial, no key,
no display licence. The long-term path is agents collecting
declared payouts from open issuer announcements.
"""
from datetime import date, datetime, timezone
from decimal import Decimal

from django.utils import timezone as dj_timezone

from .models import DividendPayout

# Directory exchange -> Yahoo symbol suffix.
YAHOO_SUFFIX = {
    "TSX": ".TO",
    "TSXV": ".V",
}


def yahoo_symbol(security):
    symbol = security.symbol.replace(".", "-").replace("/", "-")
    return symbol + YAHOO_SUFFIX.get(security.exchange, "")


def fetch_yfinance(security):
    """Return {'price', 'price_date', 'payouts'} or raise.

    payouts: list of dicts with ex_date, pay_date (or None),
    amount (Decimal), status ('historical' or 'declared').
    """
    import yfinance as yf

    ticker = yf.Ticker(yahoo_symbol(security))
    # One chart request carries price and dividend events. The
    # separate dividends/info endpoints need a Yahoo crumb and
    # are blocked from some datacenter addresses (Render got
    # 401 Invalid Crumb), while the chart endpoint answers.
    history = ticker.history(period="max", auto_adjust=False,
                             actions=True)
    if history.empty:
        raise ValueError("No price history from provider")
    last_row = history.iloc[-1]
    price = Decimal(str(round(float(last_row["Close"]), 4)))
    price_date = history.index[-1].date()

    payouts = []
    if "Dividends" in history.columns:
        dividend_rows = history[history["Dividends"] > 0]
        for stamp, row in dividend_rows.iterrows():
            payouts.append({
                "ex_date": stamp.date(),
                "pay_date": None,
                "amount": Decimal(str(row["Dividends"])),
                "status": "historical",
            })

    # Nearest declared payout, best effort: info may be blocked,
    # then the forecast estimates it from the pattern instead.
    try:
        info = ticker.info or {}
    except Exception:
        info = {}
    ex_ts = info.get("exDividendDate")
    rate = info.get("dividendRate")
    if ex_ts and rate and payouts:
        ex_date = datetime.fromtimestamp(ex_ts, tz=timezone.utc).date()
        if ex_date > date.today():
            year_ago = date.today().replace(year=date.today().year - 1)
            frequency = max(1, sum(
                1 for p in payouts if p["ex_date"] > year_ago))
            amount = (Decimal(str(rate)) / frequency).quantize(
                Decimal("0.000001"))
            pay_ts = info.get("dividendDate")
            payouts.append({
                "ex_date": ex_date,
                "pay_date": (
                    datetime.fromtimestamp(pay_ts, tz=timezone.utc).date()
                    if pay_ts else None
                ),
                "amount": amount,
                "status": "declared",
            })

    return {"price": price, "price_date": price_date, "payouts": payouts}


def import_security_data(security, fetch=fetch_yfinance):
    """Fetch and record price + payouts for one security.

    Re-import replaces provider rows for the same ex-dates; it
    never deletes. Returns True on success. On failure the error
    is recorded on the security and False is returned, so adding
    a ticker never breaks because the provider is down.
    """
    try:
        data = fetch(security)
    except Exception as exc:  # provider down, unknown symbol, ...
        security.last_error = str(exc)[:500]
        security.refresh_failed_at = dj_timezone.now()
        security.save(update_fields=["last_error", "refresh_failed_at"])
        return False

    security.last_price = data["price"]
    security.price_date = data["price_date"]
    security.price_fetched_at = dj_timezone.now()
    security.dividends_checked_at = dj_timezone.now()
    security.last_error = ""
    security.save(update_fields=[
        "last_price", "price_date", "price_fetched_at",
        "dividends_checked_at", "last_error",
    ])

    for payout in data["payouts"]:
        DividendPayout.objects.update_or_create(
            security=security,
            ex_date=payout["ex_date"],
            defaults={
                "pay_date": payout["pay_date"],
                "amount": payout["amount"],
                "currency": security.currency,
                "status": payout["status"],
                "source": "yfinance",
                "fetched_at": dj_timezone.now(),
            },
        )
    return True
