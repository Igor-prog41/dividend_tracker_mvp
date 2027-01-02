from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from math import ceil, log10

from django.contrib.auth import login, logout
from django.contrib import messages
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .forms import LoginForm, RegistrationForm
from .models import Position, Security
from . import services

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


DEMO_BY_SYMBOL = {p["symbol"]: p for p in DEMO_POSITIONS}
GUEST_SESSION_KEY = "guest_quantities"


def default_quantities():
    return {p["symbol"]: p["quantity"] for p in DEMO_POSITIONS}


def guest_quantities(request):
    """Guest combination lives in the session, like a shop cart."""
    stored = request.session.get(GUEST_SESSION_KEY)
    if stored is None:
        stored = default_quantities()
        request.session[GUEST_SESSION_KEY] = stored
    return dict(stored)


def current_quantities(request):
    """Quantities to show: own Position rows for a signed-in user,
    the session combination for a guest. A signed-in user with no
    positions yet (registered before this step) sees the demo set;
    the first quantity change saves it as their own rows."""
    if request.user.is_authenticated:
        rows = Position.objects.filter(user=request.user)
        quantities = {row.security.symbol: row.quantity for row in rows}
        return quantities or default_quantities()
    return guest_quantities(request)


def save_quantity(user, symbol, quantity):
    """Write one quantity to the user's own Position row."""
    demo = DEMO_BY_SYMBOL.get(symbol, {})
    security, _ = Security.objects.get_or_create(
        symbol=symbol,
        defaults={
            "name": demo.get("name", symbol),
            "security_type": (
                "etf" if symbol in ("TQCD.TO", "VDY.TO") else "stock"
            ),
            "currency": "CAD",
            "last_price": (
                Decimal(str(demo["price"])) if "price" in demo else None
            ),
        },
    )
    if quantity <= 0:
        Position.objects.filter(user=user, security=security).delete()
    else:
        Position.objects.update_or_create(
            user=user, security=security,
            defaults={"quantity": quantity},
        )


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


def forecast_payouts(months, start=None, quantities=None):
    """One entry per payout, declared only for the announced next one."""
    start = start or date.today().replace(day=1)
    quantities = default_quantities() if quantities is None else quantities
    payouts = []
    for p in DEMO_POSITIONS:
        quantity = quantities.get(p["symbol"], 0)
        if quantity <= 0:
            continue
        month, first = p["next_month"], True
        while month < months:
            payouts.append({
                "symbol": p["symbol"],
                "date": payout_date(start, month, p["payout_day"]),
                "month_offset": month,
                "amount": quantity * p["dividend"],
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
    # Signed-in users land in their cabinet; the guest/sign-in/
    # register choice is only for visitors.
    if request.user.is_authenticated:
        return redirect("cabinet")
    return render(request, "home.html")


def login_view(request):
    if request.user.is_authenticated:
        return redirect("cabinet")
    form = LoginForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user())
        return redirect("cabinet")
    return render(request, "registration/login.html", {"form": form})


def register(request):
    if request.user.is_authenticated:
        return redirect("cabinet")
    form = RegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        # Capture the guest combination before login() touches the
        # session, then carry it into the new account as Position rows.
        carried = guest_quantities(request)
        user = form.save()
        for symbol, quantity in carried.items():
            if quantity > 0:
                save_quantity(user, symbol, quantity)
        login(request, user)
        request.session.pop(GUEST_SESSION_KEY, None)
        return redirect("cabinet")
    return render(request, "registration/register.html", {"form": form})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("home")


def cabinet(request):
    if request.user.is_authenticated:
        services.refresh_stale_positions(request.user)
    start = date.today().replace(day=1)
    quantities = current_quantities(request)
    positions, total_value, total_year = [], 0.0, 0.0
    for p in DEMO_POSITIONS:
        quantity = quantities.get(p["symbol"], 0)
        if quantity <= 0:
            continue
        value = quantity * p["price"]
        annual = quantity * p["dividend"] * (12 // p["frequency_months"])
        total_value += value
        total_year += annual
        next_date = payout_date(start, p["next_month"], p["payout_day"])
        positions.append({
            **p,
            "quantity": quantity,
            "price_label": f"${p['price']:,.2f} ({p['price_date']})",
            "value": money(value),
            "next_date": f"{MONTH_NAMES[next_date.month - 1]} {next_date.day}",
            "next_amount": money(quantity * p["dividend"]),
            "next_status": "declared" if p["next_declared"] else "estimated",
        })
    query = request.GET.get("q", "").strip()
    search_results = []
    if query:
        # Rank: exact symbol first, then symbol prefix, then name
        # matches. Without this, "TD" drowns in every company whose
        # name merely contains the letters td.
        search_results = list(
            Security.objects.exclude(exchange="")
            .filter(Q(symbol__istartswith=query) | Q(name__icontains=query))
            .annotate(rank=Case(
                When(symbol__iexact=query, then=Value(0)),
                When(symbol__istartswith=query, then=Value(1)),
                default=Value(2),
                output_field=IntegerField(),
            ))
            .order_by("rank", "symbol", "exchange")[:10]
        )
    if request.user.is_authenticated:
        # Directory positions join the main table; price and payout
        # stay dashes until the provider import fills them, and
        # they are not in the totals yet.
        for pos in (
            Position.objects.filter(user=request.user)
            .exclude(security__exchange="")
            .select_related("security")
            .order_by("id")
        ):
            sec = pos.security
            row = {
                "symbol": sec.symbol,
                "name": f"{sec.name} · {sec.exchange} · {sec.currency}",
                "quantity": pos.quantity,
                "price_label": "—",
                "value": "—",
                "yield_pct": "—",
                "next_date": "—",
                "next_amount": "",
                "next_status": "estimated",
                "form_id": f"id:{sec.id}",
            }
            if sec.last_price is not None:
                from datetime import date as _date
                payouts = list(sec.payouts.order_by("ex_date"))
                year_ago = _date.today().replace(
                    year=_date.today().year - 1)
                annual = sum(
                    (p.amount for p in payouts if p.ex_date > year_ago),
                    start=Decimal("0"))
                row["price_label"] = (
                    f"${sec.last_price:,.2f}"
                    + (f" ({sec.price_date:%b %d})"
                       if sec.price_date else ""))
                row["value"] = f"${sec.last_price * pos.quantity:,.2f}"
                if sec.last_price:
                    row["yield_pct"] = (
                        f"{annual / sec.last_price * 100:.1f}")
                future = [p for p in payouts
                          if p.ex_date > _date.today()]
                if future:
                    nxt = future[0]
                    row["next_date"] = (
                        f"{nxt.pay_date or nxt.ex_date:%b %d, %Y}")
                    row["next_amount"] = (
                        f"${nxt.amount * pos.quantity:,.2f}")
                    row["next_status"] = nxt.status
            positions.append(row)
    for p in positions:
        p.setdefault("form_id", p["symbol"])
    context = {
        "positions": positions,
        "query": query,
        "search_results": search_results,
        "is_guest": not request.user.is_authenticated,
        "total_value": money(total_value),
        "total_year": money(total_year),
        "total_yield": (
            f"{total_year / total_value * 100:.1f}%" if total_value else "—"
        ),
    }
    return render(request, "cabinet.html", context)


@require_POST
def add_position(request):
    """Add a directory security with quantity 1 and import its
    price and payouts right away when they are not loaded yet."""
    if not request.user.is_authenticated:
        messages.info(request, "Register or sign in to add tickers.")
        return redirect("register")
    security = Security.objects.filter(
        id=request.POST.get("security_id")).exclude(exchange="").first()
    if security is None:
        return HttpResponse("Unknown ticker", status=404)
    position, created = services.add_security_to_portfolio(
        request.user, security)
    if created:
        messages.success(
            request, f"{security.symbol} ({security.exchange}) added.")
    else:
        messages.info(
            request, f"{security.symbol} is already in your portfolio.")
    return redirect("/cabinet/#add-ticker")


@require_POST
def change_quantity(request, symbol):
    """Plus/minus one share, or set the quantity directly by typing
    a number. Guests change the session combination, signed-in
    users change only their own Position row. Reaching zero
    removes the row (the template asks for confirmation)."""
    if symbol.startswith("id:"):
        if not request.user.is_authenticated:
            return HttpResponse("Unknown ticker", status=404)
        raw = request.POST.get("quantity", "").strip()
        try:
            quantity = int(raw) if raw else 0
        except ValueError:
            return redirect("cabinet")
        services.set_position_quantity(
            request.user, symbol[3:], quantity)
        return redirect("cabinet")
    symbol = symbol.upper()
    if symbol not in DEMO_BY_SYMBOL:
        return HttpResponse("Unknown ticker", status=404)
    quantities = current_quantities(request)
    action = request.POST.get("action")
    if action == "set":
        raw = request.POST.get("quantity", "").strip()
        try:
            quantity = int(raw) if raw else 0
        except ValueError:
            return redirect("cabinet")
        quantity = max(0, min(quantity, 1_000_000))
    else:
        delta = 1 if action == "inc" else -1
        quantity = max(0, quantities.get(symbol, 0) + delta)
    if request.user.is_authenticated:
        # First change for a user with no rows yet: save the whole
        # demo set as their own, so the cabinet does not collapse
        # to a single row.
        if not Position.objects.filter(user=request.user).exists():
            for sym, qty in quantities.items():
                if qty > 0:
                    save_quantity(request.user, sym, qty)
        save_quantity(request.user, symbol, quantity)
    else:
        stored = guest_quantities(request)
        if quantity > 0:
            stored[symbol] = quantity
        else:
            stored.pop(symbol, None)
        request.session[GUEST_SESSION_KEY] = stored
    # The cabinet template restores the scroll position itself.
    return redirect("cabinet")


@require_POST
def delete_position(request, symbol):
    """Remove an added directory position by security id."""
    if request.user.is_authenticated:
        Position.objects.filter(
            user=request.user, security_id=symbol).delete()
    return redirect("cabinet")


def forecast(request):
    months = int(request.GET.get("months", 6))
    if months not in (3, 6, 12):
        months = 6
    start = date.today().replace(day=1)
    payouts = forecast_payouts(months, start, current_quantities(request))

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


def about(request):
    """About the project: what it is, how it is built, disclaimer."""
    return render(request, "about.html")


def delete_account(request):
    """Delete the signed-in account after password confirmation.
    Positions go with the user by cascade; securities stay."""
    if not request.user.is_authenticated:
        return redirect("login")
    error = None
    if request.method == "POST":
        if request.user.check_password(request.POST.get("password", "")):
            request.user.delete()
            logout(request)
            messages.success(request, "Your account has been deleted.")
            return redirect("home")
        error = "Wrong password."
    return render(request, "registration/account_delete.html",
                  {"error": error})
