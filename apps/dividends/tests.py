"""Tests for step V: email auth, guest session, user isolation.

Run with: python manage.py test
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Position, Security

User = get_user_model()
PASSWORD = "Str0ng!Pass-42"


def make_user(email):
    return User.objects.create_user(
        username=email, email=email, password=PASSWORD
    )


class AuthTests(TestCase):
    def test_register_creates_user_and_logs_in(self):
        response = self.client.post(
            reverse("register"),
            {
                "email": "Igor@Example.COM",
                "password1": PASSWORD,
                "password2": PASSWORD,
            },
        )
        self.assertRedirects(response, reverse("cabinet"))
        user = User.objects.get()
        # Email is the identifier, stored lower-case in both fields.
        self.assertEqual(user.email, "igor@example.com")
        self.assertEqual(user.username, "igor@example.com")

    def test_duplicate_email_rejected(self):
        make_user("a@example.com")
        response = self.client.post(
            reverse("register"),
            {
                "email": "A@example.com",
                "password1": PASSWORD,
                "password2": PASSWORD,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")
        self.assertEqual(User.objects.count(), 1)

    def test_login_and_logout(self):
        make_user("a@example.com")
        response = self.client.post(
            reverse("login"),
            {"username": "A@Example.com", "password": PASSWORD},
        )
        self.assertRedirects(response, reverse("cabinet"))
        response = self.client.post(reverse("logout"))
        self.assertRedirects(response, reverse("home"))

    def test_wrong_password_stays_on_login(self):
        make_user("a@example.com")
        response = self.client.post(
            reverse("login"),
            {"username": "a@example.com", "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please enter a correct")

    def test_logout_requires_post(self):
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)


class GuestTests(TestCase):
    def test_guest_quantity_lives_in_session_not_database(self):
        self.client.get(reverse("cabinet"))
        response = self.client.post(
            reverse("change_quantity", args=["TD.TO"]), {"action": "inc"}
        )
        self.assertRedirects(response, reverse("cabinet"))
        self.assertEqual(
            self.client.session["guest_quantities"]["TD.TO"], 51
        )
        self.assertEqual(Position.objects.count(), 0)

    def test_guest_combination_carried_into_account(self):
        self.client.get(reverse("cabinet"))
        self.client.post(
            reverse("change_quantity", args=["TD.TO"]), {"action": "inc"}
        )
        self.client.post(
            reverse("change_quantity", args=["VDY.TO"]), {"action": "dec"}
        )
        response = self.client.post(
            reverse("register"),
            {
                "email": "new@example.com",
                "password1": PASSWORD,
                "password2": PASSWORD,
            },
        )
        self.assertRedirects(response, reverse("cabinet"))
        user = User.objects.get(email="new@example.com")
        quantities = {
            p.security.symbol: p.quantity
            for p in Position.objects.filter(user=user)
        }
        self.assertEqual(quantities["TD.TO"], 51)
        self.assertEqual(quantities["VDY.TO"], 99)
        self.assertEqual(len(quantities), 10)

    def test_guest_sets_quantity_by_typing(self):
        self.client.get(reverse("cabinet"))
        self.client.post(
            reverse("change_quantity", args=["TD.TO"]),
            {"action": "set", "quantity": "300"},
        )
        self.assertEqual(
            self.client.session["guest_quantities"]["TD.TO"], 300
        )
        # Zero removes the row from the combination.
        self.client.post(
            reverse("change_quantity", args=["TD.TO"]),
            {"action": "set", "quantity": "0"},
        )
        self.assertNotIn("TD.TO", self.client.session["guest_quantities"])
        # Garbage input changes nothing.
        self.client.post(
            reverse("change_quantity", args=["RY.TO"]),
            {"action": "set", "quantity": "abc"},
        )
        self.assertEqual(
            self.client.session["guest_quantities"]["RY.TO"], 40
        )

    def test_unknown_ticker_404(self):
        response = self.client.post(
            reverse("change_quantity", args=["XXX.TO"]), {"action": "inc"}
        )
        self.assertEqual(response.status_code, 404)


class IsolationTests(TestCase):
    """Each user sees and changes only their own Position rows."""

    def setUp(self):
        self.alice = make_user("alice@example.com")
        self.bob = make_user("bob@example.com")
        self.td = Security.objects.create(symbol="TD.TO", name="TD")
        self.ry = Security.objects.create(symbol="RY.TO", name="RY")
        Position.objects.create(user=self.alice, security=self.td, quantity=51)
        Position.objects.create(user=self.bob, security=self.ry, quantity=41)

    def test_cabinet_shows_only_own_positions(self):
        self.client.force_login(self.alice)
        response = self.client.get(reverse("cabinet"))
        self.assertContains(response, "TD.TO")
        self.assertNotContains(response, "RY.TO")

        self.client.force_login(self.bob)
        response = self.client.get(reverse("cabinet"))
        self.assertContains(response, "RY.TO")
        self.assertNotContains(response, "TD.TO")

    def test_change_quantity_touches_only_own_row(self):
        self.client.force_login(self.alice)
        self.client.post(
            reverse("change_quantity", args=["TD.TO"]), {"action": "inc"}
        )
        self.assertEqual(
            Position.objects.get(user=self.alice, security=self.td).quantity,
            52,
        )
        # Bob's rows are untouched, and no TD row appeared for him.
        self.assertEqual(
            Position.objects.get(user=self.bob, security=self.ry).quantity,
            41,
        )
        self.assertFalse(
            Position.objects.filter(user=self.bob, security=self.td).exists()
        )

    def test_first_change_saves_demo_set_as_own_rows(self):
        # A user registered before step V2 has no rows yet: the first
        # quantity change saves the whole demo set as their own.
        carol = make_user("carol@example.com")
        self.client.force_login(carol)
        self.client.post(
            reverse("change_quantity", args=["TD.TO"]), {"action": "inc"}
        )
        quantities = {
            p.security.symbol: p.quantity
            for p in Position.objects.filter(user=carol)
        }
        self.assertEqual(quantities["TD.TO"], 51)
        self.assertEqual(len(quantities), 10)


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


class DirectorySearchTests(TestCase):
    def setUp(self):
        from apps.dividends.models import Security
        self.td_tsx = Security.objects.create(
            symbol="TD", name="Toronto-Dominion Bank", exchange="TSX",
            currency="CAD")
        Security.objects.create(
            symbol="TD", name="Toronto-Dominion Bank", exchange="NYSE",
            currency="USD")
        Security.objects.create(
            symbol="TD.TO", name="Toronto-Dominion Bank", exchange="",
            currency="CAD")

    def test_search_shows_directory_rows_not_demo(self):
        response = self.client.get("/cabinet/", {"q": "TD"})
        self.assertContains(response, "TSX")
        self.assertContains(response, "NYSE")
        results = response.context["search_results"]
        self.assertEqual(len(results), 2)

    def test_exact_symbol_ranks_first(self):
        from apps.dividends.models import Security
        Security.objects.create(
            symbol="AAA", name="Outdoor TD Holdings", exchange="NYSE",
            currency="USD")
        response = self.client.get("/cabinet/", {"q": "TD"})
        results = response.context["search_results"]
        self.assertEqual(results[0].symbol, "TD")
        self.assertEqual(results[-1].symbol, "AAA")

    def test_add_position_creates_row_once(self):
        from apps.dividends.models import Position
        self.client.post("/register/", {
            "email": "a@example.com",
            "password1": "Str0ng-pass-123",
            "password2": "Str0ng-pass-123",
        })
        self.client.post("/cabinet/add/", {"security_id": self.td_tsx.id})
        self.client.post("/cabinet/add/", {"security_id": self.td_tsx.id})
        positions = Position.objects.filter(security=self.td_tsx)
        self.assertEqual(positions.count(), 1)
        self.assertEqual(positions.first().quantity, 1)

    def test_guest_cannot_add(self):
        from apps.dividends.models import Position
        response = self.client.post(
            "/cabinet/add/", {"security_id": self.td_tsx.id})
        self.assertEqual(Position.objects.count(), 0)
        self.assertRedirects(response, "/register/")


class AccountTests(TestCase):
    def register(self):
        return self.client.post("/register/", {
            "email": "a@example.com",
            "password1": "Str0ng-pass-123",
            "password2": "Str0ng-pass-123",
        })

    def test_change_password(self):
        self.register()
        response = self.client.post("/account/password/", {
            "old_password": "Str0ng-pass-123",
            "new_password1": "An0ther-pass-456",
            "new_password2": "An0ther-pass-456",
        })
        self.assertRedirects(response, "/cabinet/")
        self.client.post("/logout/")
        response = self.client.post("/login/", {
            "username": "a@example.com",
            "password": "An0ther-pass-456",
        })
        self.assertRedirects(response, "/cabinet/")

    def test_delete_account_needs_password(self):
        from django.contrib.auth import get_user_model
        self.register()
        self.client.post("/account/delete/", {"password": "wrong"})
        self.assertTrue(get_user_model().objects.exists())
        response = self.client.post(
            "/account/delete/", {"password": "Str0ng-pass-123"})
        self.assertRedirects(response, "/")
        self.assertFalse(get_user_model().objects.exists())


class AddedRowTests(TestCase):
    def test_added_security_in_main_table_and_quantity_editable(self):
        from apps.dividends.models import Position, Security
        sec = Security.objects.create(
            symbol="FTS", name="Fortis", exchange="TSX", currency="CAD")
        self.client.post("/register/", {
            "email": "a@example.com",
            "password1": "Str0ng-pass-123",
            "password2": "Str0ng-pass-123",
        })
        self.client.post("/cabinet/add/", {"security_id": sec.id})
        response = self.client.get("/cabinet/")
        self.assertContains(response, "Fortis · TSX · CAD")
        self.client.post(f"/cabinet/id:{sec.id}/quantity/",
                         {"action": "set", "quantity": "25"})
        self.assertEqual(
            Position.objects.get(security=sec).quantity, 25)
        self.client.post(f"/cabinet/id:{sec.id}/quantity/",
                         {"action": "set", "quantity": "0"})
        self.assertFalse(Position.objects.filter(security=sec).exists())

    def test_home_redirects_signed_in_to_cabinet(self):
        self.client.post("/register/", {
            "email": "a@example.com",
            "password1": "Str0ng-pass-123",
            "password2": "Str0ng-pass-123",
        })
        self.assertRedirects(self.client.get("/"), "/cabinet/")
