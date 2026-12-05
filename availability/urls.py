from django.urls import path

from . import views

urlpatterns = [
    path("leaves/", views.leave_list, name="leaves"),
    path("leaves/new/", views.leave_create, name="leave-new"),
    path("leaves/<int:pk>/edit/", views.leave_edit, name="leave-edit"),
    path("leaves/<int:pk>/status/<str:status>/", views.leave_status, name="leave-status"),
    path("leaves/<int:pk>/delete/", views.leave_delete, name="leave-delete"),
    path("compoff/", views.compoff_overview, name="compoff"),
    path("compoff/credit/new/", views.credit_create, name="credit-new"),
    path("compoff/credit/<int:pk>/cancel/", views.credit_cancel, name="credit-cancel"),
    path("compoff/redemption/new/", views.redemption_create, name="redemption-new"),
    path("compoff/redemption/<int:pk>/<str:action>/", views.redemption_action, name="redemption-action"),
]