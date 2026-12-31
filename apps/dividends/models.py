from django.conf import settings
from django.db import models


class Security(models.Model):
    """A stock or ETF. Market data is cached per ticker, not per user.
    Securities are never deleted; positions point here with PROTECT."""

    class SecurityType(models.TextChoices):
        STOCK = "stock", "Stock"
        ETF = "etf", "ETF"

    class Meta:
        constraints = [

            models.UniqueConstraint(

                fields=["symbol", "exchange"],

                name="unique_security_per_exchange",

            ),

        ]

    symbol = models.CharField(max_length=20)  # e.g. TD.TO
    name = models.CharField(max_length=200, blank=True)
    security_type = models.CharField(
        max_length=10, choices=SecurityType, default=SecurityType.STOCK
    )
    currency = models.CharField(max_length=3, default="CAD")
    exchange = models.CharField(max_length=20, blank=True)

    last_price = models.DecimalField(
        max_digits=12, decimal_places=4, null=True, blank=True
    )
    price_date = models.DateField(null=True, blank=True)  # close date
    price_fetched_at = models.DateTimeField(null=True, blank=True)
    dividends_checked_at = models.DateTimeField(null=True, blank=True)

    # Lazy-refresh lock with expiry, plus last failure, so a broken
    # source is not retried on every cabinet open.
    refresh_lock_until = models.DateTimeField(null=True, blank=True)
    refresh_failed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.symbol = self.symbol.strip().upper()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.symbol


class DividendPayout(models.Model):
    """One dividend payment. Full history is stored; the forecast is
    computed from it on the fly. A declared payout is written here
    right away, not into the security row. No manual overrides:
    a wrong import is fixed by re-importing the security."""

    class Kind(models.TextChoices):
        REGULAR = "regular", "Regular"
        SPECIAL = "special", "Special"

    class Status(models.TextChoices):
        DECLARED = "declared", "Declared"
        HISTORICAL = "historical", "Historical"

    security = models.ForeignKey(
        Security, on_delete=models.CASCADE, related_name="payouts"
    )
    ex_date = models.DateField()
    pay_date = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=6)
    currency = models.CharField(max_length=3)
    kind = models.CharField(max_length=10, choices=Kind, default=Kind.REGULAR)
    status = models.CharField(
        max_length=12, choices=Status, default=Status.HISTORICAL
    )
    source = models.CharField(max_length=50, blank=True)
    fetched_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["security", "ex_date"], name="unique_payout_per_ex_date"
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="payout_amount_positive"
            ),
        ]
        ordering = ["ex_date"]

    def __str__(self):
        return f"{self.security.symbol} {self.ex_date} {self.amount}"


class Position(models.Model):
    """A user position: ticker plus whole quantity only.
    Guests have no rows here; their combination lives in the session."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="positions"
    )
    security = models.ForeignKey(
        Security, on_delete=models.PROTECT, related_name="positions"
    )
    quantity = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "security"], name="unique_position_per_user"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="position_quantity_positive"
            ),
        ]

    def __str__(self):
        return f"{self.user} {self.security.symbol} x{self.quantity}"
