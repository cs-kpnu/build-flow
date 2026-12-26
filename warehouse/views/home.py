from django.shortcuts import redirect
from django.contrib.auth.decorators import login_required


@login_required
def home(request):
    """
    View-диспетчер: перенаправляє користувача на відповідний дашборд залежно від ролі.
    Використовується як LOGIN_REDIRECT_URL.
    """
    # Якщо менеджер або адмін (is_staff) - на дашборд менеджера
    if request.user.is_staff:
        return redirect("manager_dashboard")

    # Логіст і фінансист мають власні стартові сторінки
    from ..roles import is_logistics, is_finance

    if is_logistics(request.user):
        return redirect("logistics_monitor")
    if is_finance(request.user):
        return redirect("reports_dashboard")

    # Інакше (прораб/звичайний користувач) - на основний дашборд (index)
    # index - це view general.index, який вже містить логіку для прораба
    return redirect("index")
