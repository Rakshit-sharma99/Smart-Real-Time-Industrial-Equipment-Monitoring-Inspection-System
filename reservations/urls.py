from django.urls import path

from . import views

app_name = "reservations"

urlpatterns = [
    path("", views.reservation_list, name="list"),
    path("live/", views.reservation_list_fragment, name="list_fragment"),
    path("desk/", views.desk, name="desk"),
    path("book/", views.book, name="book"),
    path("walk-in/", views.walk_in, name="walk_in"),
    path("queue/add/", views.waitlist_add, name="waitlist_add"),
    path("queue/<int:pk>/seat/", views.waitlist_seat, name="waitlist_seat"),
    path("queue/<int:pk>/left/", views.waitlist_left, name="waitlist_left"),
    path("<int:pk>/", views.reservation_detail, name="detail"),
    path("<int:pk>/status/", views.change_status, name="change_status"),
]
