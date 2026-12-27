"""Futures Co-Pilot.

Deterministic enforcement of a reversal-only day-trading plan on S&P 500
futures (MES / ES). The model judges the chart; this package checks that the
judgement is internally consistent, does every piece of arithmetic, keeps the
day's count, and says NO TRADE whenever anything is missing.

Decision support only. Nothing in this package can place, change or cancel an
order.
"""

__version__ = "0.1.0"
