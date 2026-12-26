"""IP-адреса клієнта для журналу аудиту й обмеження спроб."""

from django.conf import settings


def get_client_ip(request):
    """
    X-Forwarded-For може надіслати будь-хто, тому віримо йому лише за проксі
    (DJANGO_BEHIND_PROXY=True) і беремо останню адресу: її дописав наш nginx,
    а все перед нею прислав сам клієнт.
    """
    if getattr(settings, "BEHIND_PROXY", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        ip = forwarded.rsplit(",", 1)[-1].strip()
        if ip:
            return ip
    return request.META.get("REMOTE_ADDR")
