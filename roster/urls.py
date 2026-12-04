from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("roster/<int:year>/<int:month>/", views.company_view, name="company"),
    path("roster/<int:year>/<int:month>/generate/", views.generate_view, name="generate"),
    path("roster/<int:year>/<int:month>/pod/<int:pod_id>/", views.pod_view, name="pod"),
    path("roster/<int:year>/<int:month>/brand/<int:brand_id>/", views.brand_view, name="brand"),
    path("roster/<int:year>/<int:month>/process/<int:process_id>/", views.process_view, name="process"),
    path("roster/<int:year>/<int:month>/employee/<int:employee_id>/", views.employee_view, name="employee"),
    path("roster/<int:year>/<int:month>/issues/", views.issues_view, name="issues"),
    path("roster/<int:year>/<int:month>/edit/cell/", views.edit_cell, name="edit-cell"),
    path("roster/<int:year>/<int:month>/edit/preview/", views.edit_preview, name="edit-preview"),
    path("roster/<int:year>/<int:month>/edit/apply/", views.edit_apply, name="edit-apply"),
]