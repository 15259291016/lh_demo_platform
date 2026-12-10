"""Offline, chronological research for 10-minute event-contract outcomes.

Prices are one-minute USD-M futures candle closes, a proxy rather than an exchange
event-contract settlement price. No execution or prediction is enabled here.
"""
from dataclasses import dataclass
from math import log, sqrt

import numpy as np

MINUTE_MS = 60_000
HORIZON = 10
LOOKBACK = 20


@dataclass(frozen=True)
class Candle:
    open_time: int
    close: float
    volume: float


def samples(candles):
    """Create samples; represent ties as -1 for settlement-aware backtests."""
    ordered = list(candles)
    if any(b.open_time <= a.open_time for a, b in zip(ordered, ordered[1:])):
        raise ValueError('candles must be strictly chronological')
    x, y, timestamps = [], [], []
    for i in range(LOOKBACK, len(ordered) - HORIZON):
        window = ordered[i - LOOKBACK:i + HORIZON + 1]
        if any(b.open_time - a.open_time != MINUTE_MS for a, b in zip(window, window[1:])):
            continue
        if any(c.close <= 0 or not np.isfinite(c.close) or c.volume < 0 or not np.isfinite(c.volume) for c in window):
            continue
        now = ordered[i].close
        future = ordered[i + HORIZON].close
        returns = [log(ordered[j].close / ordered[j - 1].close) for j in range(i - 9, i + 1)]
        avg_volume = sum(c.volume for c in ordered[i - 19:i + 1]) / 20
        features = [log(now / ordered[i - k].close) for k in (1, 3, 5, 10)]
        features += [sqrt(sum(r * r for r in returns) / len(returns)),
                     ordered[i].volume / avg_volume if avg_volume else 0.0]
        x.append(features)
        y.append(-1 if future == now else int(future > now))
        # Open timestamp of next candle: the close is not observable before then.
        timestamps.append(ordered[i].open_time + MINUTE_MS)
    return np.asarray(x, dtype=float).reshape((-1, 6)), np.asarray(y, dtype=int), np.asarray(timestamps, dtype=np.int64)


def temporal_split(timestamps, train_fraction=0.6, validation_fraction=0.2):
    """Purge training/validation labels crossing the next partition boundary."""
    n = len(timestamps)
    if n < 100 or not (0 < train_fraction < 1 and 0 < validation_fraction < 1 - train_fraction):
        raise ValueError('insufficient samples or invalid split')
    a, b = int(n * train_fraction), int(n * (train_fraction + validation_fraction))
    train = np.flatnonzero(timestamps[:a] + HORIZON * MINUTE_MS < timestamps[a])
    valid = np.flatnonzero((timestamps >= timestamps[a]) & (timestamps + HORIZON * MINUTE_MS < timestamps[b]))
    test = np.arange(b, n)
    return train, valid, test


def fit_logistic(x, y, steps=1000, learning_rate=0.1):
    mask = y != -1
    x, y = x[mask], y[mask]
    if len(y) < 50 or len(np.unique(y)) != 2:
        raise ValueError('training requires at least 50 samples and both outcomes')
    mean = x.mean(axis=0)
    scale = x.std(axis=0)
    scale[scale < 1e-12] = 1.0
    z = np.column_stack([np.ones(len(x)), (x - mean) / scale])
    weights = np.zeros(z.shape[1])
    for _ in range(steps):
        p = 1 / (1 + np.exp(-np.clip(z @ weights, -35, 35)))
        weights -= learning_rate * (z.T @ (p - y) / len(y))
    return mean, scale, weights


def predict(model, x):
    mean, scale, weights = model
    z = np.column_stack([np.ones(len(x)), (x - mean) / scale])
    return 1 / (1 + np.exp(-np.clip(z @ weights, -35, 35)))


def evaluate(probabilities, outcomes, threshold, payout=0.8):
    """Research-only per-signal results; ignores overlap, fees and execution slippage."""
    p, y = np.asarray(probabilities), np.asarray(outcomes)
    if not 0.5 < threshold < 1 or not 0 < payout <= 1:
        raise ValueError('invalid threshold or payout')
    selected = (p >= threshold) | (p <= 1 - threshold)
    wins = ((p >= threshold) & (y == 1)) | ((p <= 1 - threshold) & (y == 0))
    count = int(selected.sum())
    won = int((selected & wins).sum())
    ties = int((selected & (y == -1)).sum())
    directional = y != -1
    return {'signals': count, 'wins': won, 'win_rate': won / count if count else None,
            'ties': ties, 'unit_profit': won * payout - (count - won - ties),
            'brier_score': float(np.mean((p[directional] - y[directional]) ** 2)) if directional.any() else None}


def backtest(probabilities, outcomes, timestamps, threshold, payout=0.8):
    """Chronological unit-stake proxy simulation with at most one open position."""
    evaluate(probabilities, outcomes, threshold, payout)
    p, y, ts = np.asarray(probabilities), np.asarray(outcomes), np.asarray(timestamps)
    if len(p) != len(y) or len(p) != len(ts) or np.any(np.diff(ts) <= 0):
        raise ValueError('probabilities, outcomes and timestamps must align chronologically')
    next_allowed, equity, peak, drawdown, count, wins = -1, 0.0, 0.0, 0.0, 0, 0
    for probability, outcome, stamp in zip(p, y, ts):
        if stamp < next_allowed or (1 - threshold < probability < threshold):
            continue
        win = (probability >= threshold and outcome == 1) or (probability <= 1 - threshold and outcome == 0)
        count += 1
        wins += int(win)
        equity += 0 if outcome == -1 else (payout if win else -1)
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
        next_allowed = stamp + HORIZON * MINUTE_MS
    return {'trades': count, 'wins': wins, 'win_rate': wins / count if count else None,
            'unit_profit': round(equity, 8), 'max_drawdown_units': round(drawdown, 8)}
