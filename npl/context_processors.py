from django.conf import settings


def league_links(request):
    """Outside links every page's nav needs."""
    return {"auction_portal_url": getattr(settings, "AUCTION_PORTAL_URL", "")}
