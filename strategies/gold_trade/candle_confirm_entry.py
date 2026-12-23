"""Closed breakout candle check shared by the Exness strategy variants."""

from math import isfinite


def confirms_breakout(candle, direction, boundary, atr, body_atr_min, close_fraction):
    open_price = float(candle["open"])
    high_price = float(candle["high"])
    low_price = float(candle["low"])
    close_price = float(candle["close"])
    values = (open_price, high_price, low_price, close_price, boundary, atr,
              body_atr_min, close_fraction)
    if not all(isfinite(value) for value in values):
        return False
    if direction not in (-1, 1) or atr <= 0 or body_atr_min < 0:
        return False
    if not 0.5 <= close_fraction <= 1.0 or not low_price < high_price:
        return False
    if not low_price <= min(open_price, close_price) <= max(open_price, close_price) <= high_price:
        return False

    body = (close_price - open_price) * direction
    if body <= 0 or body < body_atr_min * atr or (close_price - boundary) * direction <= 0:
        return False
    distance = close_price - low_price if direction == 1 else high_price - close_price
    return distance >= (high_price - low_price) * close_fraction
