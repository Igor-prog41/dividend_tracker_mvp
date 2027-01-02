"""Tests for step V: email auth, guest session, user isolation.

Run with: python manage.py test
"""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase


class CleanCacheTestCase(TestCase):
    def setUp(self):
        cache.clear()
from django.urls import reverse

from apps.dividends.models import Position, Security

User = get_user_model()
PASSWORD = "Str0ng!Pass-42"


def make_user(email):
    return User.objects.create_user(
        username=email, email=email, password=PASSWORD
    )


class AuthTests(CleanCacheTestCase):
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

def seed_demo_directory():
    from apps.dividends import services
    for sym, exch, _qty in services.DEMO_PORTFOLIO:
        Security.objects.get_or_create(
            symbol=sym, exchange=exch,
            defaults={"name": sym, "currency": "CAD"})


class GuestTests(CleanCacheTestCase):
    def setUp(self):
        seed_demo_directory()
    def test_guest_quantity_lives_in_session_not_database(self):
        self.client.get(reverse("cabinet"))
        response = self.client.post(
            reverse("change_quantity", args=["TD"]), {"action": "set", "quantity": "51"}
        )
        self.assertRedirects(response, reverse("cabinet"))
        self.assertEqual(
            self.client.session["guest_quantities"]["TD"], 51
        )
        self.assertEqual(Position.objects.count(), 0)

    def test_guest_combination_carried_into_account(self):
        self.client.get(reverse("cabinet"))
        self.client.post(
            reverse("change_quantity", args=["TD"]), {"action": "set", "quantity": "51"}
        )
        self.client.post(
            reverse("change_quantity", args=["VDY"]),
            {"action": "set", "quantity": "99"},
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
        self.assertEqual(quantities["TD"], 51)
        self.assertEqual(quantities["VDY"], 99)
        self.assertEqual(len(quantities), 10)

    def test_guest_sets_quantity_by_typing(self):
        self.client.get(reverse("cabinet"))
        self.client.post(
            reverse("change_quantity", args=["TD"]),
            {"action": "set", "quantity": "300"},
        )
        self.assertEqual(
            self.client.session["guest_quantities"]["TD"], 300
        )
        # Zero removes the row from the combination.
        self.client.post(
            reverse("change_quantity", args=["TD"]),
            {"action": "set", "quantity": "0"},
        )
        self.assertNotIn("TD", self.client.session["guest_quantities"])
        # Garbage input changes nothing.
        self.client.post(
            reverse("change_quantity", args=["RY"]),
            {"action": "set", "quantity": "abc"},
        )
        self.assertEqual(
            self.client.session["guest_quantities"]["RY"], 40
        )

    def test_unknown_ticker_404(self):
        response = self.client.post(
            reverse("change_quantity", args=["XXX"]), {"action": "inc"}
        )
        self.assertEqual(response.status_code, 404)

class IsolationTests(CleanCacheTestCase):
    """Each user sees and changes only their own Position rows."""

    def setUp(self):
        self.alice = make_user("alice@example.com")
        self.bob = make_user("bob@example.com")
        self.td = Security.objects.create(symbol="TD", name="TD", exchange="TSX")
        self.ry = Security.objects.create(symbol="RY", name="RY", exchange="TSX")
        Position.objects.create(user=self.alice, security=self.td, quantity=51)
        Position.objects.create(user=self.bob, security=self.ry, quantity=41)

    def test_cabinet_shows_only_own_positions(self):
        self.client.force_login(self.alice)
        response = self.client.get(reverse("cabinet"))
        self.assertContains(response, "TD · TSX")
        self.assertNotContains(response, "RY · TSX")

        self.client.force_login(self.bob)
        response = self.client.get(reverse("cabinet"))
        self.assertContains(response, "RY · TSX")
        self.assertNotContains(response, "TD · TSX")

    def test_change_quantity_touches_only_own_row(self):
        self.client.force_login(self.alice)
        self.client.post(
            f"/cabinet/id:{self.td.id}/quantity/",
            {"action": "set", "quantity": "52"},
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

    def test_demo_row_merges_into_directory_security(self):
        carol = make_user("carol@example.com")
        demo = Security.objects.create(symbol="TD.TO", name="TD", exchange="")
        Position.objects.create(user=carol, security=demo, quantity=51)
        self.client.force_login(carol)
        self.client.get(reverse("cabinet"))
        quantities = {
            p.security.symbol: p.quantity
            for p in Position.objects.filter(user=carol)
        }
        self.assertEqual(quantities, {"TD": 51})
        self.assertFalse(Security.objects.filter(symbol="TD.TO").exists())

class DirectorySearchTests(CleanCacheTestCase):
    def setUp(self):
        from apps.dividends.models import Security
        self.td_tsx = Security.objects.create(
            symbol="TD", name="Toronto-Dominion Bank", exchange="TSX",
            currency="CAD")
        Security.objects.create(
            symbol="TD", name="Toronto-Dominion Bank", exchange="NYSE",
            currency="USD")
        Security.objects.create(
            symbol="TD", name="Toronto-Dominion Bank", exchange="",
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
        other = Security.objects.create(
            symbol="XYZ", name="Example Corp", exchange="TSX",
            currency="CAD")
        self.client.post("/cabinet/add/", {"security_id": other.id})
        self.client.post("/cabinet/add/", {"security_id": other.id})
        positions = Position.objects.filter(security=other)
        self.assertEqual(positions.count(), 1)
        self.assertEqual(positions.first().quantity, 1)

    def test_guest_cannot_add(self):
        from apps.dividends.models import Position
        response = self.client.post(
            "/cabinet/add/", {"security_id": self.td_tsx.id})
        self.assertEqual(Position.objects.count(), 0)
        self.assertRedirects(response, "/register/")

class AccountTests(CleanCacheTestCase):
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

class AddedRowTests(CleanCacheTestCase):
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


class RateLimitTests(CleanCacheTestCase):
    def test_login_throttled_after_limit(self):
        from django.core.cache import cache
        cache.clear()
        for _ in range(10):
            self.client.post("/login/", {"username": "x", "password": "y"})
        response = self.client.post(
            "/login/", {"username": "x", "password": "y"})
        self.assertContains(response, "Too many attempts")
