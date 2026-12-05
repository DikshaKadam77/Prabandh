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
    path("tenants/<slug:slug>/sales/", views.SaleListView.as_view()),
    path("tenants/<slug:slug>/sales/<str:sale_id>/", views.SaleDetailView.as_view()),
    path("tenants/<slug:slug>/sales/<str:sale_id>/cancel/", views.SaleCancelView.as_view()),
    path("tenants/<slug:slug>/products/<str:product_id>/stock/", views.ProductStockView.as_view()),
    path("tenants/<slug:slug>/alerts/low-stock/", views.LowStockView.as_view()),
    path("tenants/<slug:slug>/alerts/expiring/", views.ExpiringView.as_view()),
    path("tenants/<slug:slug>/reports/sales-summary/", views.SalesSummaryView.as_view()),
    path("tenants/<slug:slug>/reports/daily-sales/", views.DailySalesView.as_view()),
    path("tenants/<slug:slug>/reports/top-products/", views.TopProductsView.as_view()),
    path("tenants/<slug:slug>/reports/gst-summary/", views.GstSummaryView.as_view()),
    path("auth/register/", views.RegisterView.as_view()),
    path("auth/login/", views.LoginView.as_view()),
    path("auth/me/", views.MeView.as_view()),
]