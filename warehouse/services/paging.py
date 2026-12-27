"""Поділ довгих списків на сторінки."""

from django.core.paginator import Paginator

ROWS_PER_PAGE = 50
# Друк бере весь список одразу. Більше рядків телефон і принтер уже не подужають,
# для такого обсягу є Excel.
PRINT_LIMIT = 2000


def paginate(request, items, per_page=ROWS_PER_PAGE, param="page", anchor=""):
    """
    Повертає потрібну сторінку списку (QuerySet або list) для шаблонів
    `_pagination.html` і `_print_button.html`.

    `param`: ім'я номера сторінки в адресі, якщо списків на сторінці кілька.
    `anchor`: id блоку, до якого повернутися після переходу.
    """
    print_all = request.GET.get("print") == "all"
    if print_all:
        page = Paginator(items, PRINT_LIMIT).get_page(1)
    else:
        page = Paginator(items, per_page).get_page(request.GET.get(param))
    page.param = param
    page.anchor = anchor
    page.print_all = print_all
    page.numbers = list(
        page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)
    )
    return page
