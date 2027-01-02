"""Service-time thresholds Lukas confirmed for outright assignments.

MLS figures on the sheet are years and days, not a true decimal: 5.000 is
five years and zero days. Five years or more will not accept an outright.
Under five years, outright waivers can clear. The flag stays on the player
after a release and a repurchase, even if a later row omits the MLS cell.
"""

import re
from decimal import Decimal, InvalidOperation

FIVE_PLUS = Decimal("5.000")


def service_amount(player):
    if player.service_time is not None:
        return Decimal(player.service_time)
    text = (getattr(player, "mls_time", None) or "").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def mark_five_plus(player):
    """Set the sticky flag when the stored figure has reached five years."""
    amount = service_amount(player)
    if amount is not None and amount >= FIVE_PLUS:
        player.five_plus_service = True
    return player.five_plus_service


def has_five_plus_service(player):
    if player.five_plus_service:
        return True
    amount = service_amount(player)
    return amount is not None and amount >= FIVE_PLUS


def format_mls(text):
    """MLS as years.days with three digits of days: 9.09 is 9.090, 16.1 is 16.100.

    The days are a string, not a decimal fraction, and a spreadsheet number cell
    drops the trailing zeros (the sheet's 8.040 came through as 8.04). Anything
    that is not years.days comes back as it was.
    """
    text = (text or "").strip()
    match = re.fullmatch(r"(\d+)\.(\d{1,3})", text)
    if match:
        return f"{match.group(1)}.{match.group(2).ljust(3, '0')}"
    return text
