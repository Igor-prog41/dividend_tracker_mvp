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
