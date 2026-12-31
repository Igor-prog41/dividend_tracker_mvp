from django.contrib import admin

from .models import DividendPayout, Position, Security


@admin.register(Security)
class SecurityAdmin(admin.ModelAdmin):
    list_display = ("symbol", "name", "exchange", "security_type", "currency", "last_price", "price_date")
    list_filter = ("exchange", "security_type", "currency")
    search_fields = ("symbol", "name")


@admin.register(DividendPayout)
class DividendPayoutAdmin(admin.ModelAdmin):
    list_display = (
        "security",
        "ex_date",
        "pay_date",
        "amount",
        "kind",
        "status",
    )
    list_filter = ("kind", "status")
    search_fields = ("security__symbol",)
    ordering = ("-ex_date",)


@admin.register(Position)
class PositionAdmin(admin.ModelAdmin):
    list_display = ("user", "security", "quantity")
    search_fields = ("user__username", "security__symbol")
