from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def page_url(context, page_obj, number):
    """Адреса іншої сторінки списку, фільтри в адресі зберігаються."""
    params = context["request"].GET.copy()
    params[page_obj.param] = number
    anchor = f"#{page_obj.anchor}" if page_obj.anchor else ""
    return f"?{params.urlencode()}{anchor}"


@register.simple_tag(takes_context=True)
def print_all_url(context):
    """Адреса тієї самої сторінки з усіма рядками, готова до друку."""
    params = context["request"].GET.copy()
    for name in [n for n in params if n.endswith("page")]:
        del params[name]
    params["print"] = "all"
    return f"?{params.urlencode()}"
