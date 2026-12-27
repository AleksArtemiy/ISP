from django.urls import path
from .views import (
    OrderCreateView, OrderDetailView, OrderUpdateView, complete_order, download_file, legacy_list_redirect,
)

app_name = 'prescriptions'

urlpatterns = [
    path('files/<int:pk>/download/', download_file, name='file_download'),
    path('', legacy_list_redirect),
    path('create/', OrderCreateView.as_view(), name='order_create'),
    path('update/<int:pk>/', OrderUpdateView.as_view(), name='order_update'),
    path('complete/<int:pk>/', complete_order, name='complete_order'),
    path('<int:pk>/', OrderDetailView.as_view(), name='order_detail'),
]
