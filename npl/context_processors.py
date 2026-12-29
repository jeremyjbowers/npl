from django.conf import settings


def league_links(request):
    """Outside links every page's nav needs, and whether to show the site's auctions."""
    from npl.models import LeagueSettings

    try:
        show = LeagueSettings.site_auctions_visible_to(getattr(request, "user", None))
        public = LeagueSettings.site_auctions_visible_to(None)
        on_site = public and LeagueSettings.offseason_auctions_are_open()
    except Exception:
        show = public = on_site = False
    return {
        "auction_portal_url": getattr(settings, "AUCTION_PORTAL_URL", ""),
        "show_site_auctions": show,
        "auctions_on_site": on_site,
    }
