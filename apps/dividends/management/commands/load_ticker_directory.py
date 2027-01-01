"""Load the US ticker directory from Nasdaq Trader symbol files.

Downloads nasdaqlisted.txt and otherlisted.txt, parses the
pipe-separated rows and upserts Security rows keyed by
(symbol, exchange). Directory rows carry name, type and currency
only; price and payout fields stay empty until a user picks the
ticker and the provider import fills them.

Runs from build.sh after migrations. Skips the download when the
directory is already loaded and younger than 30 days, so ordinary
deploys do not touch the database or the exchange sites. A failed
download prints a warning and exits cleanly: the deploy continues
with the previous directory.
"""

import urllib.request
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Count, Max
from django.utils import timezone

from apps.dividends.models import Security

NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
EXCHANGE_CODES = {
    "N": "NYSE",
    "A": "NYSE American",
    "P": "NYSE Arca",
    "Z": "Cboe BZX",
    "V": "IEX",
}
US_EXCHANGES = ["NASDAQ", *EXCHANGE_CODES.values()]
CA_EXCHANGES = ["TSX", "TSXV"]
TMX_URL = "https://www.tsx.com/en/resource/571"  # latest issuers workbook
MAX_AGE = timedelta(days=30)


def parse_nasdaq(text):
    """Rows from nasdaqlisted.txt -> list of dicts."""
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split("|")
        if len(parts) < 7 or parts[3] == "Y":  # test issue
            continue
        symbol = parts[0].strip().upper()
        if not symbol or "$" in symbol or " " in symbol:
            continue
        rows.append({
            "symbol": symbol,
            "name": parts[1].strip()[:200],
            "exchange": "NASDAQ",
            "security_type": "etf" if parts[6] == "Y" else "stock",
            "currency": "USD",
        })
    return rows


def parse_other(text):
    """Rows from otherlisted.txt -> list of dicts."""
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split("|")
        if len(parts) < 7 or parts[6] == "Y":  # test issue
            continue
        symbol = parts[0].strip().upper()
        exchange = EXCHANGE_CODES.get(parts[2].strip())
        if not symbol or "$" in symbol or " " in symbol or exchange is None:
            continue
        rows.append({
            "symbol": symbol,
            "name": parts[1].strip()[:200],
            "exchange": exchange,
            "security_type": "etf" if parts[4] == "Y" else "stock",
            "currency": "USD",
        })
    return rows


def parse_tmx(content):
    """TMX issuers workbook bytes -> list of dicts, TSX and TSXV sheets."""
    import io

    import openpyxl

    rows = []
    workbook = openpyxl.load_workbook(
        io.BytesIO(content), read_only=True, data_only=True)
    for sheet in workbook.worksheets:
        header = None
        for row in sheet.iter_rows(values_only=True):
            if header is None:
                if row and "Name" in row and any(
                        c and "Ticker" in str(c) for c in row):
                    header = {str(c).replace("\n", " ").strip(): i
                              for i, c in enumerate(row) if c}
                continue
            name = row[header["Name"]]
            symbol = row[header["Root Ticker"]]
            exchange = row[header["Exchange"]]
            if not name or not symbol or exchange not in CA_EXCHANGES:
                continue
            symbol = str(symbol).strip().upper()
            sector = row[header.get("Sector", -1)] if "Sector" in header else ""
            rows.append({
                "symbol": symbol,
                "name": str(name).strip()[:200],
                "exchange": exchange,
                "security_type": "etf" if sector == "ETP" else "stock",
                "currency": "USD" if symbol.endswith(".U") else "CAD",
            })
    return rows


def fetch(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "dividend-tracker directory loader"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


class Command(BaseCommand):
    help = "Load or refresh the US ticker directory from Nasdaq Trader."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force", action="store_true",
            help="Reload even when the directory is fresh.")

    def handle(self, *args, **options):
        stats = Security.objects.filter(
            exchange__in=US_EXCHANGES + CA_EXCHANGES).aggregate(
            n=Count("id"), newest=Max("created_at"))
        fresh = (
            stats["n"] >= 1000
            and stats["newest"] is not None
            and timezone.now() - stats["newest"] < MAX_AGE
        )
        if fresh and not options["force"]:
            self.stdout.write(
                f"Directory fresh ({stats['n']} rows), skipping.")
            return
        try:
            rows = parse_nasdaq(fetch(NASDAQ_URL))
            rows += parse_other(fetch(OTHER_URL))
            request = urllib.request.Request(
                TMX_URL, headers={"User-Agent": "dividend-tracker"})
            with urllib.request.urlopen(request, timeout=60) as response:
                rows += parse_tmx(response.read())
        except Exception as exc:  # deploy must not fail on the directory
            self.stdout.write(self.style.WARNING(
                f"Directory download failed, keeping old data: {exc}"))
            return
        existing = {
            (s.symbol, s.exchange): s
            for s in Security.objects.filter(exchange__in=US_EXCHANGES + CA_EXCHANGES)
        }
        to_create, to_update = [], []
        for row in rows:
            found = existing.get((row["symbol"], row["exchange"]))
            if found is None:
                to_create.append(Security(**row))
            elif found.name != row["name"] or \
                    found.security_type != row["security_type"]:
                found.name = row["name"]
                found.security_type = row["security_type"]
                to_update.append(found)
        Security.objects.bulk_create(to_create, ignore_conflicts=True)
        Security.objects.bulk_update(to_update, ["name", "security_type"])
        self.stdout.write(
            f"Directory: {len(rows)} listed, "
            f"{len(to_create)} new, {len(to_update)} updated.")
