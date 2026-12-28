from django.conf import settings


def league_links(request):
    """Outside links every page's nav needs."""
    from npl.models import LeagueSettings

    try:
        on_site = LeagueSettings.offseason_auctions_are_open()
    except Exception:
        on_site = False
    return {
        "auction_portal_url": getattr(settings, "AUCTION_PORTAL_URL", ""),
        "auctions_on_site": on_site,
    }
