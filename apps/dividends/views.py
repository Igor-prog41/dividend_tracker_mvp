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

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTH_FULL = ["January", "February", "March", "April", "May", "June",
              "July", "August", "September", "October", "November",
              "December"]


GUEST_SESSION_KEY = "guest_quantities"


def default_quantities():
    return {sym: qty for sym, _exch, qty in services.DEMO_PORTFOLIO}


def guest_quantities(request):
    """Guest combination lives in the session, like a shop cart."""
    stored = request.session.get(GUEST_SESSION_KEY)
    if stored is None:
        stored = default_quantities()
        request.session[GUEST_SESSION_KEY] = stored
    return dict(stored)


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



def rate_limited(request, action, limit=10, window=600):
    """Simple per-IP throttle for login/register POSTs.

    Returns True when this IP exceeded the limit in the window.
    Counts attempts in the cache; a successful login clears it.
    """
    from django.core.cache import cache
    ip = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0] \
        or request.META.get("REMOTE_ADDR", "?")
    key = f"rl:{action}:{ip}"
    count = cache.get(key, 0)
    if count >= limit:
        return True
    cache.set(key, count + 1, window)
    return False


def login_view(request):
    if request.user.is_authenticated:
        return redirect("cabinet")
    if request.method == "POST" and rate_limited(request, "login"):
        messages.error(
            request, "Too many attempts. Try again in a few minutes.")
        return render(request, "registration/login.html",
                      {"form": LoginForm(request)})
    form = LoginForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user())
        return redirect("cabinet")
    return render(request, "registration/login.html", {"form": form})


def register(request):
    if request.user.is_authenticated:
        return redirect("cabinet")
    if request.method == "POST" and rate_limited(request, "register", 5):
        messages.error(
            request, "Too many attempts. Try again in a few minutes.")
        return render(request, "registration/register.html",
                      {"form": RegistrationForm()})
    form = RegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        # Capture the guest combination before login() touches the
        # session, then carry it into the new account as Position rows.
        carried = guest_quantities(request)
        user = form.save()
        for sec, _qty in services.demo_securities():
            quantity = carried.get(sec.symbol, 0)
            if quantity > 0:
                Position.objects.update_or_create(
                    user=user, security=sec,
                    defaults={"quantity": quantity})
        login(request, user)
        request.session.pop(GUEST_SESSION_KEY, None)
        return redirect("cabinet")
    return render(request, "registration/register.html", {"form": form})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("home")



def display_currency(request):
    """CAD/USD toggle, kept in the session. Returns
    (currency, rate, rate_date)."""
    chosen = request.GET.get("currency", "").upper()
    if chosen in ("CAD", "USD"):
        request.session["display_currency"] = chosen
    currency = request.session.get("display_currency", "CAD")
    rate, rate_date = services.usd_cad_rate()
    return currency, rate, rate_date


def cabinet(request):
    if request.user.is_authenticated:
        services.merge_demo_positions(request.user)
        services.refresh_stale_positions(request.user)
        rows = [
            (pos.security, pos.quantity)
            for pos in Position.objects.filter(user=request.user)
            .select_related("security").order_by("id")
        ]
        if not rows:
            rows = services.demo_securities()
    else:
        quantities = guest_quantities(request)
        rows = [(sec, quantities.get(sec.symbol, qty))
                for sec, qty in services.demo_securities()]
    currency, rate, rate_date = display_currency(request)
    positions, total_value, total_year = [], Decimal("0"), Decimal("0")
    for sec, quantity in rows:
        if quantity <= 0:
            continue
        annual = services.convert(
            services.annual_dividend_per_share(sec) * quantity,
            sec.currency, currency, rate)
        row = {
            "symbol": sec.symbol,
            "name": f"{sec.name} · {sec.exchange} · {sec.currency}",
            "quantity": quantity,
            "price_label": "—",
            "value": "—",
            "yield_pct": "—",
            "next_date": "—",
            "next_amount": "",
            "next_status": "estimated",
            "form_id": f"id:{sec.id}" if request.user.is_authenticated
                       else sec.symbol,
        }
        if sec.last_price is not None:
            value = services.convert(
                sec.last_price * quantity, sec.currency, currency, rate)
            total_value += value
            total_year += annual
            row["price_label"] = (
                f"${sec.last_price:,.2f}"
                + (f" ({sec.price_date:%b %d})" if sec.price_date else ""))
            row["value"] = money(value)
            if sec.last_price:
                row["yield_pct"] = f"{services.annual_dividend_per_share(sec) / sec.last_price * 100:.1f}"
        nxt = services.next_payout(sec)
        if nxt:
            row["next_date"] = f"{nxt['date']:%b %d, %Y}"
            row["next_amount"] = money(services.convert(
                nxt["amount_per_share"] * quantity,
                sec.currency, currency, rate))
            row["next_status"] = nxt["status"]
        positions.append(row)
    query = request.GET.get("q", "").strip()
    search_results = []
    if query:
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
        "currency": currency,
        "fx_label": (
            f"rate {rate:.4f} ({rate_date:%b %d})" if rate
            else "USD/CAD rate unavailable"),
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
    if symbol not in default_quantities():
        return HttpResponse("Unknown ticker", status=404)
    if request.user.is_authenticated:
        return redirect("cabinet")
    raw = request.POST.get("quantity", "").strip()
    try:
        quantity = int(raw) if raw else 0
    except ValueError:
        return redirect("cabinet")
    quantity = max(0, min(quantity, 1_000_000))
    stored = guest_quantities(request)
    if quantity > 0:
        stored[symbol] = quantity
    else:
        stored.pop(symbol, None)
    request.session[GUEST_SESSION_KEY] = stored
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
    if request.user.is_authenticated:
        services.merge_demo_positions(request.user)
        rows = [
            (pos.security, pos.quantity)
            for pos in Position.objects.filter(user=request.user)
            .select_related("security").order_by("id")
        ] or services.demo_securities()
    else:
        quantities = guest_quantities(request)
        rows = [(sec, quantities.get(sec.symbol, qty))
                for sec, qty in services.demo_securities()]
    currency, rate, rate_date = display_currency(request)
    payouts = []
    for sec, quantity in rows:
        if quantity <= 0:
            continue
        for payout in services.estimate_payouts(sec, months):
            if payout["date"] < start:
                continue
            month_offset = (
                (payout["date"].year - start.year) * 12
                + payout["date"].month - start.month)
            if month_offset >= months:
                continue
            payouts.append({
                "symbol": sec.symbol,
                "date": payout["date"],
                "month_offset": month_offset,
                "amount": float(services.convert(
                    payout["amount_per_share"] * quantity,
                    sec.currency, currency, rate)),
                "status": payout["status"],
            })
    payouts.sort(key=lambda x: (x["date"], x["symbol"]))

    month_cards = []
    for offset in range(months):
        rows_m = [p for p in payouts if p["month_offset"] == offset]
        month = add_months(start, offset)
        month_cards.append({
            "label": f"{MONTH_FULL[month.month - 1]} {month.year}",
            "subtotal": money(sum(p["amount"] for p in rows_m)),
            "rows": [{
                "date": f"{MONTH_NAMES[p['date'].month - 1]} {p['date'].day}",
                "symbol": p["symbol"],
                "amount": money(p["amount"]),
                "status": p["status"],
            } for p in rows_m],
        })

    context = {
        "months": months,
        "chart": chart_geometry(payouts, months, start),
        "chart_narrow": (chart_geometry(payouts, months, start,
                                         bucket="monthly")
                         if months == 12 else None),
        "month_cards": month_cards,
        "total": money(sum(p["amount"] for p in payouts)),
        "currency": currency,
        "fx_label": (
            f"rate {rate:.4f} ({rate_date:%b %d})" if rate
            else "USD/CAD rate unavailable"),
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
