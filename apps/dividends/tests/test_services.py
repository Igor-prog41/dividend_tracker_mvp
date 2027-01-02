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


class ServiceTests(TestCase):
    def make_security(self, **kwargs):
        from apps.dividends.models import Security
        defaults = {"symbol": "FTS", "name": "Fortis",
                    "exchange": "TSX", "currency": "CAD"}
        defaults.update(kwargs)
        return Security.objects.create(**defaults)

    def test_staleness_rules(self):
        from datetime import date, timedelta
        from decimal import Decimal
        from django.utils import timezone
        from apps.dividends.models import DividendPayout
        from apps.dividends.services import security_needs_refresh
        sec = self.make_security()
        self.assertTrue(security_needs_refresh(sec))  # no price
        sec.last_price = Decimal("60.50")
        sec.dividends_checked_at = timezone.now()
        sec.save()
        self.assertTrue(security_needs_refresh(sec))  # no payouts
        DividendPayout.objects.create(
            security=sec, ex_date=date.today() + timedelta(days=30),
            amount=Decimal("0.665"), currency="CAD",
            status="declared", source="test")
        self.assertFalse(security_needs_refresh(sec))  # fresh
        sec.dividends_checked_at = timezone.now() - timedelta(days=1)
        sec.save()
        self.assertTrue(security_needs_refresh(sec))  # checked yesterday


class EstimateTests(TestCase):
    def test_quarterly_pattern_estimates_yellow(self):
        from datetime import date, timedelta
        from decimal import Decimal
        from apps.dividends.models import DividendPayout
        from apps.dividends.services import estimate_payouts
        sec = Security.objects.create(
            symbol="TD", name="TD", exchange="TSX", currency="CAD")
        today = date(2027, 1, 15)
        for ex in [date(2026, 1, 9), date(2026, 4, 9),
                   date(2026, 7, 10), date(2026, 10, 9)]:
            DividendPayout.objects.create(
                security=sec, ex_date=ex,
                pay_date=ex + timedelta(days=22),
                amount=Decimal("1.12"), currency="CAD",
                status="historical", source="test")
        upcoming = estimate_payouts(sec, 6, today=today)
        self.assertTrue(upcoming)
        self.assertEqual(upcoming[0]["status"], "estimated")
        self.assertEqual(upcoming[0]["amount_per_share"], Decimal("1.12"))
        self.assertEqual(upcoming[0]["date"], date(2027, 1, 31))


class CurrencyTests(TestCase):
    def test_convert_both_ways(self):
        from decimal import Decimal
        from apps.dividends.services import convert
        rate = Decimal("1.45")
        self.assertEqual(
            convert(Decimal("100"), "USD", "CAD", rate),
            Decimal("145.00"))
        self.assertAlmostEqual(
            float(convert(Decimal("145"), "CAD", "USD", rate)), 100.0)
        self.assertEqual(
            convert(Decimal("100"), "CAD", "CAD", rate),
            Decimal("100"))
        self.assertEqual(
            convert(Decimal("100"), "USD", "CAD", None),
            Decimal("100"))

    def test_currency_toggle_sticks_in_session(self):
        seed = self.client.get("/cabinet/", {"currency": "USD"})
        self.assertEqual(self.client.session["display_currency"], "USD")
        self.assertContains(seed, "rate")
