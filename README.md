# Dividend Tracker

A what-if dividend forecast: pick securities, set whole-share quantities, and
see the payouts expected over the next 12 months — by date, by month, and as a
chart. It answers one question: *if I held this combination, what would land in
my account, and when?*

Built with Python and Django. Server-rendered pages, custom CSS (no Bootstrap),
a hand-drawn SVG chart, and almost no JavaScript.

> Status: work in progress, live at
> [dividend-tracker-mvp.onrender.com](https://dividend-tracker-mvp.onrender.com/).
> Accounts, the guest flow, and the cabinet work on demo data and are
> covered by tests. Live data import is the next step.

## How it works

- **Guest first.** A visitor gets a fixed, realistic demo set and can change
  quantities freely. The combination lives in the browser session — nothing is
  written to the database. Registering carries the combination into the new
  account, the way a shopping cart survives checkout.
- **Email is the only identifier.** Registration writes the email into both
  `email` and `username`, so Django's built-in authentication works without a
  custom user model, and a future "Sign in with Google" needs no schema change.
- **Quantities are whole shares.** Integer only, changed with −/+ forms.
  Reducing the last share asks for confirmation before the row is removed.
- **Declared vs. estimated payouts are kept apart.** A payout counts as
  declared only when both amount and pay date come from an issuer
  announcement. Anything extrapolated from a rate is marked as an estimate,
  in the data and in the chart, and is never stored as if it were declared.
- **Prices are optional and dated.** Each security stores only its latest
  price and the date that price is valid for — no price history. The date is
  shown next to every price, so a partially refreshed set stays honest instead
  of pretending to be current. A server-side switch can hide prices entirely;
  the dividend forecast keeps working without them.
- **User isolation is tested, not assumed.** The test suite covers
  registration, duplicate-email rejection, login/logout, guest session
  behaviour, carry-over on registration, and that one user can never see or
  change another user's positions.

## Architecture

![Architecture: one database, three interfaces](docs/architecture.svg)

One database, three interfaces planned around it:

1. **Client API** — serves prices and the computed forecast identically to
   every client (web now, Android later), so the math lives in exactly one
   place.
2. **Agent write API** (planned last) — a separate, revocable key per agent
   for entering declared payouts from open issuer announcements, with an
   audit log in its own table.
3. **Provider adapters** — one adapter per data provider, all writing through
   a single recording path, so the system is not tied to any one source.

Ticker lookup follows the same order: search the local database first, then
provider APIs, and if a ticker is found nowhere, show a "being searched for"
placeholder and queue it for manual research instead of returning an error.

## Running locally

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Tests:

```bash
python manage.py test
```

Locally it runs on SQLite with no configuration. Production settings
(Postgres via `DATABASE_URL`, allowed hosts, secure cookies) switch on purely
through environment variables.

## Roadmap

- [x] Data models and admin
- [x] Cabinet and forecast pages with the demo set
- [x] Email registration, sign-in, sign-out
- [x] Guest session quantities with carry-over into an account
- [x] Isolation tests in the repository
- [x] Deploy the skeleton to Render with a separate Postgres database
- [ ] Data import through provider adapters
- [ ] Client API, then the Android client on top of it
- [ ] Agent write API with audit log
- [ ] Privacy policy page and account deletion

## Notes

- This is a personal learning and portfolio project, not a financial product.
  Estimated dividends are not a guarantee of future payments.
- Developed by Igor with AI assistance (Muse). Architecture, product
  decisions, and backend designed by the author; backend code was drafted
  with the assistant and checked by hand. The frontend — templates,
  CSS, and the chart — was built entirely by Muse.
