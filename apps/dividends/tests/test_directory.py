"""Tests for step V: email auth, guest session, user isolation.

Run with: python manage.py test
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.dividends.models import Position, Security

User = get_user_model()
PASSWORD = "Str0ng!Pass-42"


def make_user(email):
    return User.objects.create_user(
        username=email, email=email, password=PASSWORD
    )


class DirectoryParserTests(TestCase):
    def test_parse_nasdaq_skips_test_issues(self):
        from apps.dividends.management.commands.load_ticker_directory import (
            parse_nasdaq,
        )
        text = (
            "Symbol|Security Name|Market Category|Test Issue|"
            "Financial Status|Round Lot Size|ETF|NextShares\n"
            "AAPL|Apple Inc.|Q|N|N|100|N|N\n"
            "QQQ|Invesco QQQ|G|N|N|100|Y|N\n"
            "TEST|Test Issue|Q|Y|N|100|N|N\n"
            "File Creation Time: 1231202618:01|||||||\n"
        )
        rows = parse_nasdaq(text)
        self.assertEqual([r["symbol"] for r in rows], ["AAPL", "QQQ"])
        self.assertEqual(rows[1]["security_type"], "etf")
        self.assertEqual(rows[0]["exchange"], "NASDAQ")

    def test_parse_other_maps_exchange_codes(self):
        from apps.dividends.management.commands.load_ticker_directory import (
            parse_other,
        )
        text = (
            "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|"
            "Round Lot Size|Test Issue|NASDAQ Symbol\n"
            "TD|Toronto-Dominion Bank|N|TD|N|100|N|TD\n"
            "SPY|SPDR S&P 500|P|SPY|Y|100|N|SPY\n"
        )
        rows = parse_other(text)
        self.assertEqual(rows[0]["exchange"], "NYSE")
        self.assertEqual(rows[1]["exchange"], "NYSE Arca")
        self.assertEqual(rows[1]["security_type"], "etf")

    def test_parse_tmx_workbook(self):
        import io

        import openpyxl

        from apps.dividends.management.commands.load_ticker_directory import (
            parse_tmx,
        )
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(["Co_ID", "Exchange", "Name", "Root\nTicker", "Sector"])
        sheet.append(["1", "TSX", "Toronto-Dominion Bank", "TD",
                      "Financial Services"])
        sheet.append(["2", "TSX", "TD Q Canadian Dividend ETF", "TQCD",
                      "ETP"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        rows = parse_tmx(buffer.getvalue())
        self.assertEqual([r["symbol"] for r in rows], ["TD", "TQCD"])
        self.assertEqual(rows[0]["currency"], "CAD")
        self.assertEqual(rows[1]["security_type"], "etf")

class DirectoryCommandTests(TestCase):
    def test_load_is_idempotent_and_skips_when_fresh(self):
        from unittest import mock

        from django.core.management import call_command

        from apps.dividends.management.commands import load_ticker_directory
        from apps.dividends.models import Security

        nasdaq = (
            "Symbol|Security Name|Market Category|Test Issue|"
            "Financial Status|Round Lot Size|ETF|NextShares\n"
            + "".join(
                f"T{i}|Company {i}|Q|N|N|100|N|N\n" for i in range(1001))
        )
        other = (
            "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|"
            "Round Lot Size|Test Issue|NASDAQ Symbol\n"
        )
        with mock.patch.object(
                load_ticker_directory, "fetch",
                side_effect=[nasdaq, other]), \
                mock.patch.object(
                    load_ticker_directory, "parse_tmx", return_value=[]), \
                mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b""
            call_command("load_ticker_directory")
            self.assertEqual(Security.objects.count(), 1001)
            # Fresh directory: second run skips the download entirely.
            call_command("load_ticker_directory")
            self.assertEqual(Security.objects.count(), 1001)
