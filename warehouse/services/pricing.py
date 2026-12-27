"""
Середня ціна матеріалу: скільки коштує те, що зараз лежить на складах.

Рахуємо рух матеріалу по всій фірмі від першої операції. Закупівля змішується з тим, що
ще лишилося, а витрачене забирає свою вартість із собою. Тому давно використана дешева
партія вже не занижує вартість нової.
"""

from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction

from ..models import Material, Transaction

CENT = Decimal("0.01")


def _average_after_each_move(moves):
    """
    [(рух, середня ціна після нього)] або None, якщо жодна закупівля не має ціни.

    Прихід без ціни входить у залишок за середньою. Те, що прийшло ще до першої відомої
    ціни, рахуємо за нею: іншої оцінки немає. Переміщення вартості фірми не змінює.
    """
    first_price = next((m.price for m in moves if _is_purchase(m) and m.price), None)
    if first_price is None:
        return None
    average, stock, result = first_price, Decimal("0"), []
    for move in moves:
        if _is_purchase(move):
            if move.price:
                # Операцію могли внести заднім числом, тож залишок на ту дату буває мінусом
                left = max(stock, Decimal("0"))
                average = (left * average + move.quantity * move.price) / (
                    left + move.quantity
                )
            stock += move.quantity
        elif not move.transfer_group_id:
            stock -= move.quantity
        result.append((move, average))
    return result


def _is_purchase(move):
    return move.transaction_type == "IN" and not move.transfer_group_id


def preview_material(material):
    """
    (нова середня ціна, {ціна: [номери списань і переміщень, записаних по 0 грн]}).
    Ціна None, якщо рахувати її нема з чого: тоді лишається та, що в довіднику.
    """
    moves = list(
        Transaction.objects.filter(material=material)
        .only("transaction_type", "transfer_group_id", "quantity", "price")
        .order_by("date", "id")
    )
    history = _average_after_each_move(moves)
    if history is None:
        return None, {}
    unpriced = {}
    for move, average in history:
        if not move.price and not _is_purchase(move):
            unpriced.setdefault(_round(average), []).append(move.pk)
    return _round(history[-1][1]), unpriced


def _round(price):
    return price.quantize(CENT, rounding=ROUND_HALF_UP)


@transaction.atomic
def refresh_material_price(material):
    """
    Перераховує середню ціну. Списання й переміщення, проведені по 0 грн, бо ціни ще не
    знали, отримують ціну на свою дату. Решту записаних цін не змінює.
    """
    Material.objects.select_for_update().get(pk=material.pk)
    price, unpriced = preview_material(material)
    if price is None:
        return
    for move_price, pks in unpriced.items():
        Transaction.objects.filter(pk__in=pks).update(price=move_price)
    Material.objects.filter(pk=material.pk).update(current_avg_price=price)
    material.current_avg_price = price
