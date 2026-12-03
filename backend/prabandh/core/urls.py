from django.urls import path

from . import views

urlpatterns = [
    path("health/", views.HealthView.as_view()),
    path("tenants/", views.TenantListView.as_view()),
    path("tenants/<slug:slug>/", views.TenantDetailView.as_view()),
    path("tenants/<slug:slug>/store-types/", views.StoreTypeListView.as_view()),
    path("tenants/<slug:slug>/stores/", views.StoreListView.as_view()),
    path("tenants/<slug:slug>/stores/<str:store_id>/", views.StoreDetailView.as_view()),
    path("tenants/<slug:slug>/products/", views.ProductListView.as_view()),
    path("tenants/<slug:slug>/products/<str:product_id>/", views.ProductDetailView.as_view()),
    path("auth/register/", views.RegisterView.as_view()),
    path("auth/login/", views.LoginView.as_view()),
    path("auth/me/", views.MeView.as_view()),
]