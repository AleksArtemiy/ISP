from django.urls import path
from . import views

app_name = "funding"

urlpatterns = [
    path("", views.funding_list, name="funding_list"),
    path("create/", views.funding_create, name="funding_create"),
    path("<int:pk>/status/", views.funding_change_status, name="funding_change_status"),
]