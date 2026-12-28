from calendar import monthrange
from datetime import date, timedelta
from math import ceil, log10

from django.http import HttpResponse
from django.shortcuts import render

# Demo data for step B. Replaced by database + provider import in step 2.
# Same demo portfolio as the Android client. price_date is per ticker:
# a partial refresh (some prices fresh, some a week old) is normal.
DEMO_POSITIONS = [
    {"symbol": "TD.TO", "name": "Toronto-Dominion Bank", "quantity": 50,
     "price": 112.40, "price_date": "Dec 22", "yield_pct": 4.1,
     "dividend": 1.16, "frequency_months": 3, "next_month": 0,
     "payout_day": 31, "next_declared": True},
    {"symbol": "RY.TO", "name": "Royal Bank of Canada", "quantity": 40,
     "price": 178.20, "price_date": "Dec 22", "yield_pct": 4.2,
     "dividend": 1.89, "frequency_months": 3, "next_month": 1,
     "payout_day": 24, "next_declared": True},
    {"symbol": "NA.TO", "name": "National Bank of Canada", "quantity": 30,
     "price": 138.50, "price_date": "Dec 19", "yield_pct": 4.1,
     "dividend": 1.43, "frequency_months": 3, "next_month": 1,
     "payout_day": 1, "next_declared": True},
    {"symbol": "FTS.TO", "name": "Fortis", "quantity": 60,
     "price": 68.90, "price_date": "Dec 18", "yield_pct": 3.9,
     "dividend": 0.665, "frequency_months": 3, "next_month": 2,
     "payout_day": 1, "next_declared": True},
    {"symbol": "BMO.TO", "name": "Bank of Montreal", "quantity": 25,
     "price": 145.00, "price_date": "Dec 22", "yield_pct": 4.5,
     "dividend": 1.63, "frequency_months": 3, "next_month": 1,
     "payout_day": 26, "next_declared": False},
    {"symbol": "TRP.TO", "name": "TC Energy", "quantity": 45,
     "price": 74.00, "price_date": "Dec 15", "yield_pct": 4.6,
     "dividend": 0.85, "frequency_months": 3, "next_month": 0,
     "payout_day": 31, "next_declared": False},
    {"symbol": "GWO.TO", "name": "Great-West Lifeco", "quantity": 35,
     "price": 52.00, "price_date": "Dec 19", "yield_pct": 4.7,
     "dividend": 0.61, "frequency_months": 3, "next_month": 2,
     "payout_day": 31, "next_declared": False},
    {"symbol": "FTT.TO", "name": "Finning International", "quantity": 20,
     "price": 52.00, "price_date": "Dec 12", "yield_pct": 3.4,
     "dividend": 0.445, "frequency_months": 3, "next_month": 2,
     "payout_day": 12, "next_declared": False},
    {"symbol": "TQCD.TO", "name": "TD Canadian Dividend ETF", "quantity": 300,
     "price": 29.10, "price_date": "Dec 22", "yield_pct": 2.9,
     "dividend": 0.07, "frequency_months": 1, "next_month": 0,
     "payout_day": 8, "next_declared": False},
    {"symbol": "VDY.TO", "name": "Vanguard FTSE Cdn High Div Yield",
     "quantity": 100, "price": 77.65, "price_date": "Dec 20",
     "yield_pct": 3.7, "dividend": 0.24, "frequency_months": 1,
     "next_month": 0, "payout_day": 8, "next_declared": False},
]

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTH_FULL = ["January", "February", "March", "April", "May", "June",
              "July", "August", "September", "October", "November",
              "December"]


def money(value):
    return f"${value:,.2f}"


def add_months(start, offset):
    """First day of the month `offset` months after `start` (day=1)."""
    total = start.year * 12 + (start.month - 1) + offset
    return date(total // 12, total % 12 + 1, 1)


def payout_date(start, month_offset, day):
    month = add_months(start, month_offset)
    return date(month.year, month.month,
                min(day, monthrange(month.year, month.month)[1]))


def forecast_payouts(months, start=None):
    """One entry per payout, declared only for the announced next one."""
    start = start or date.today().replace(day=1)
    payouts = []
    for p in DEMO_POSITIONS:
        month, first = p["next_month"], True
        while month < months:
            payouts.append({
                "symbol": p["symbol"],
                "date": payout_date(start, month, p["payout_day"]),
                "month_offset": month,
                "amount": p["quantity"] * p["dividend"],
                "status": "declared" if first and p["next_declared"]
                          else "estimated",
            })
            first = False
            month += p["frequency_months"]
    return sorted(payouts, key=lambda x: (x["date"], x["symbol"]))


def nice_ceiling(peak):
    """Smallest 1/2/2.5/5 x 10^n value strictly above peak * 1.15,
    so no bar can ever reach the top of the plot."""
    target = peak * 1.15
    if target <= 0:
        return 10.0
    step = 10 ** int(log10(target))
    for mult in (1, 2, 2.5, 5, 10):
        if mult * step > target:
            return mult * step
    return 10 * step


def chart_geometry(payouts, months, start=None, bucket=None):
    """Server-rendered SVG geometry on a calendar axis.

    Aggregation: 3 months = one column per day, 6 and 12 months =
    weekly buckets (~4 columns per month on the web). Monthly buckets
    only for the narrow-screen 12-month variant (bucket="monthly").
    Bars sit at their real dates, gaps stay empty. Declared part is
    stacked at the bottom, estimated on top.
    """
    bucket_mode = bucket or ("daily" if months == 3 else "weekly")
    start = start or date.today().replace(day=1)
    end = add_months(start, months)
    total_days = (end - start).days

    width, height = 920, 340
    left, right, top, bottom = 58, 10, 14, 36
    plot_w = width - left - right
    plot_h = height - top - bottom
    baseline = top + plot_h

    def x_of(day):
        return left + (day - start).days / total_days * plot_w

    # Bucket payouts: key -> [bucket_start, bucket_end, declared, estimated]
    buckets = {}
    for p in payouts:
        if bucket_mode == "daily":
            b_start, b_end = p["date"], p["date"] + timedelta(days=1)
        elif bucket_mode == "weekly":
            offset = (p["date"] - start).days // 7
            b_start = start + timedelta(days=offset * 7)
            b_end = b_start + timedelta(days=7)
        else:
            b_start = p["date"].replace(day=1)
            b_end = add_months(b_start, 1)
        entry = buckets.setdefault(b_start, [b_start, b_end, 0.0, 0.0])
        entry[2 if p["status"] == "declared" else 3] += p["amount"]

    peak = max((d + e for _, _, d, e in buckets.values()), default=0)
    ceiling = nice_ceiling(peak)

    def y_of(value):
        return baseline - value / ceiling * plot_h

    # Cap bar width and center it in its calendar slot, so weekly bars
    # stay narrow columns with visible gaps instead of filling the slot
    # (adjacent full-slot bars read as one monthly block). Monthly
    # narrow-screen bars may be wider, but still leave a gap.
    max_bar_w = 44.0 if bucket_mode == "monthly" else 18.0
    bars = []
    for b_start, b_end, declared, estimated in sorted(buckets.values()):
        slot_x = x_of(b_start)
        slot_w = x_of(b_end) - slot_x
        w = max(2.0, min(slot_w * 0.6, max_bar_w))
        # Center in the full slot; clamp so a bucket clipped by the
        # horizon end still gets a full-width bar inside the plot.
        x = min(max(slot_x + (slot_w - w) / 2, left), width - right - w)
        bars.append({
            "x": round(x, 1), "w": round(w, 1),
            "declared_y": round(y_of(declared), 1),
            "declared_h": round(baseline - y_of(declared), 1),
            "estimated_y": round(y_of(declared + estimated), 1),
            "estimated_h": round(y_of(declared) - y_of(declared + estimated), 1),
            "title": (f"{b_start:%b %d}: {money(declared + estimated)} "
                      f"(declared {money(declared)}, "
                      f"estimated {money(estimated)})"),
        })

    ticks = [{"value": f"${ceiling * i / 4:,.0f}",
              "y": round(y_of(ceiling * i / 4), 1)} for i in range(5)]

    separators, labels = [], []
    for offset in range(months):
        month = add_months(start, offset)
        if offset:
            separators.append(round(x_of(month), 1))
        mid = month + timedelta(days=monthrange(month.year, month.month)[1] // 2)
        labels.append({"x": round(x_of(mid), 1),
                       "text": MONTH_NAMES[month.month - 1]})

    return {
        "width": width, "height": height, "left": left,
        "right": width - right, "top": top, "baseline": baseline,
        "ceiling": ceiling, "peak": peak, "bars": bars,
        "ticks": ticks, "separators": separators, "labels": labels,
    }


def home(request):
    return render(request, "home.html")


def login_view(request):
    return render(request, "registration/login.html")


def register(request):
    return render(request, "registration/register.html")


def logout_view(request):
    return HttpResponse("Logout")


def cabinet(request):
    start = date.today().replace(day=1)
    positions, total_value, total_year = [], 0.0, 0.0
    for p in DEMO_POSITIONS:
        value = p["quantity"] * p["price"]
        annual = p["quantity"] * p["dividend"] * (12 // p["frequency_months"])
        total_value += value
        total_year += annual
        next_date = payout_date(start, p["next_month"], p["payout_day"])
        positions.append({
            **p,
            "price_label": f"${p['price']:,.2f} ({p['price_date']})",
            "value": money(value),
            "next_date": f"{MONTH_NAMES[next_date.month - 1]} {next_date.day}",
            "next_amount": money(p["quantity"] * p["dividend"]),
            "next_status": "declared" if p["next_declared"] else "estimated",
        })
    context = {
        "positions": positions,
        "total_value": money(total_value),
        "total_year": money(total_year),
        "total_yield": f"{total_year / total_value * 100:.1f}%",
    }
    return render(request, "cabinet.html", context)


def add_position(request):
    return HttpResponse("Add position")


def change_quantity(request, symbol):
    return HttpResponse(f"Change quantity: {symbol}")


def delete_position(request, symbol):
    return HttpResponse(f"Delete position: {symbol}")


def forecast(request):
    months = int(request.GET.get("months", 6))
    if months not in (3, 6, 12):
        months = 6
    start = date.today().replace(day=1)
    payouts = forecast_payouts(months, start)

    month_cards = []
    for offset in range(months):
        rows = [p for p in payouts if p["month_offset"] == offset]
        month = add_months(start, offset)
        month_cards.append({
            "label": f"{MONTH_FULL[month.month - 1]} {month.year}",
            "subtotal": money(sum(p["amount"] for p in rows)),
            "rows": [{
                "date": f"{MONTH_NAMES[p['date'].month - 1]} {p['date'].day}",
                "symbol": p["symbol"],
                "amount": money(p["amount"]),
                "status": p["status"],
            } for p in rows],
        })

    context = {
        "months": months,
        "chart": chart_geometry(payouts, months, start),
        # Narrow screens get one column per month at 12 months;
        # CSS in app.css swaps the two charts at 640px.
        "chart_narrow": (chart_geometry(payouts, months, start,
                                         bucket="monthly")
                         if months == 12 else None),
        "month_cards": month_cards,
        "total": money(sum(p["amount"] for p in payouts)),
    }
    return render(request, "forecast.html", context)
