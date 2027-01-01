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


class ImportTests(TestCase):
    def make_security(self):
        from apps.dividends.models import Security
        return Security.objects.create(
            symbol="FTS", name="Fortis", exchange="TSX",
            currency="CAD")

    def test_import_records_price_and_payouts(self):
        from datetime import date
        from decimal import Decimal
        from apps.dividends.providers import import_security_data
        sec = self.make_security()

        def fake_fetch(security):
            return {
                "price": Decimal("60.50"),
                "price_date": date(2026, 12, 31),
                "payouts": [
                    {"ex_date": date(2026, 11, 16), "pay_date": None,
                     "amount": Decimal("0.665"), "status": "historical"},
                    {"ex_date": date(2027, 2, 16),
                     "pay_date": date(2027, 3, 1),
                     "amount": Decimal("0.665"), "status": "declared"},
                ],
            }

        self.assertTrue(import_security_data(sec, fetch=fake_fetch))
        sec.refresh_from_db()
        self.assertEqual(sec.last_price, Decimal("60.50"))
        self.assertEqual(sec.payouts.count(), 2)
        # Re-import does not duplicate.
        self.assertTrue(import_security_data(sec, fetch=fake_fetch))
        self.assertEqual(sec.payouts.count(), 2)

    def test_import_failure_is_recorded_not_raised(self):
        from apps.dividends.providers import import_security_data
        sec = self.make_security()

        def broken_fetch(security):
            raise ValueError("provider down")

        self.assertFalse(import_security_data(sec, fetch=broken_fetch))
        sec.refresh_from_db()
        self.assertIn("provider down", sec.last_error)
        self.assertIsNone(sec.last_price)

    def test_yahoo_symbol_mapping(self):
        from apps.dividends.providers import yahoo_symbol
        sec = self.make_security()
        self.assertEqual(yahoo_symbol(sec), "FTS.TO")
        sec.exchange = "NYSE"
        sec.symbol = "BRK.B"
        self.assertEqual(yahoo_symbol(sec), "BRK-B")
