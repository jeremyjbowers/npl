"""Offseason rules taken from Lukas's 2026 scripts.

The scripts themselves stay in ``scripts/lukas``. The functions here are the
parts the site can run without PyTorch: how a season of days becomes the next
MLS figure, the pre-arbitration raises, and the reader for the salary file
the net writes once a year. ``accrue_service_time`` writes the MLS figure
once the league phase is the offseason. ``turn_over_rosters`` uses the
raises and that salary file to open the next contract year.
"""
