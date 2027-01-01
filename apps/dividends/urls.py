
from django.contrib.auth import views as auth_views
from django.urls import path
from . import views
urlpatterns = [
    path("", views.home, name="home"),
    path("login/", views.login_view, name="login"),
    path("register/", views.register, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("cabinet/", views.cabinet, name="cabinet"),
    path("cabinet/add/", views.add_position, name="add_position"),
    path("cabinet/<str:symbol>/quantity/", views.change_quantity,
         name="change_quantity"),
    path("cabinet/<str:symbol>/delete/", views.delete_position,
         name="delete_position"),
    path("forecast/", views.forecast, name="forecast"),
    path("about/", views.about, name="about"),
    path("account/password/",
         auth_views.PasswordChangeView.as_view(
             template_name="registration/password_change.html",
             success_url="/cabinet/"),
         name="password_change"),
    path("account/delete/", views.delete_account, name="delete_account"),
]
