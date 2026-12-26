from .models import Order
from .views.utils import get_user_warehouses


def sidebar_warehouses(request):
    """Додає список доступних складів у контекст кожного шаблону."""
    if request.user.is_authenticated:
        warehouses = get_user_warehouses(request.user)
        first_wh = warehouses.first()
        from .roles import is_logistics, is_finance

        return {
            "sidebar_warehouses": warehouses,
            "first_warehouse": first_wh,
            # Ролі для меню (менеджер визначається через user.is_staff)
            "role_logistics": is_logistics(request.user),
            "role_finance": is_finance(request.user),
            # Скільки заявок чекають на погодження (лічильник у меню менеджера)
            "new_orders_count": Order.objects.filter(status="new").count()
            if request.user.is_staff
            else 0,
        }
    return {}
