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

    Direct chart API request: price and dividend events in one
    answer, no crumb needed. The yfinance library endpoints for
    dividends/info are blocked from some datacenter addresses
    (Render got 401 Invalid Crumb), the chart endpoint answers.
    Declared payouts are not in this feed; the forecast
    estimates the next payout from the pattern, and agents
    will add declared payouts from issuer announcements.
    """
    import requests

    response = requests.get(
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        + yahoo_symbol(security),
        params={"range": "max", "interval": "1d", "events": "div"},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=20,
    )
    response.raise_for_status()
    result = response.json()["chart"]["result"][0]
    meta = result["meta"]
    price = Decimal(str(meta["regularMarketPrice"]))
    price_date = datetime.fromtimestamp(
        meta["regularMarketTime"], tz=timezone.utc).date()

    payouts = []
    dividends = (result.get("events") or {}).get("dividends") or {}
    for event in dividends.values():
        payouts.append({
            "ex_date": datetime.fromtimestamp(
                event["date"], tz=timezone.utc).date(),
            "pay_date": None,
            "amount": Decimal(str(event["amount"])),
            "status": "historical",
        })
    payouts.sort(key=lambda p: p["ex_date"])
    return {"price": price, "price_date": price_date,
            "payouts": payouts}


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
