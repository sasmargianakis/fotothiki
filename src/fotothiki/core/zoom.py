"""Zoom levels of the photo view, as plain numbers.

A scale is device pixels per image pixel of the (cropped) picture: 1.0 is 100 %, one image pixel on one
screen pixel. "Fit" and "Fill" have no fixed scale; the view works theirs out from its size and reports
them, and the functions here take that fitted scale as ``fit``.
"""

from __future__ import annotations

import math

STEPS = (0.25, 0.33, 0.5, 0.67, 1.0, 1.5, 2.0, 3.0, 4.0, 8.0)  # the magnifier buttons and the menu
MIN = STEPS[0]
MAX = STEPS[-1]
_SAME = 1.01  # scales closer than this ratio count as one step


def lowest(fit: float | None) -> float:
    """The smallest scale allowed: 25 %, or Fit when a big photo fits only below that."""
    return min(MIN, fit) if fit else MIN


def clamp(scale: float, fit: float | None) -> float:
    return min(MAX, max(lowest(fit), scale))


def step(scale: float, up: bool) -> float:
    """The next step above (or below) ``scale``; the last step if there is none further."""
    if up:
        return next((s for s in STEPS if s > scale * _SAME), MAX)
    return next((s for s in reversed(STEPS) if s * _SAME < scale), MIN)


def slider_range(fit: float | None) -> tuple[float, float]:
    """The slider goes from Fit to the largest step (from 25 % while the fitted scale is unknown)."""
    low = min(fit, MAX) if fit else MIN
    return low, MAX


def to_slider(scale: float, fit: float | None, ticks: int) -> int:
    """Slider position (0..ticks) of ``scale``; the slider is logarithmic so each doubling is as long."""
    low, high = slider_range(fit)
    if high <= low:
        return 0
    t = (math.log(max(low, min(high, scale))) - math.log(low)) / (math.log(high) - math.log(low))
    return round(t * ticks)


def from_slider(position: int, fit: float | None, ticks: int) -> float:
    low, high = slider_range(fit)
    if high <= low or ticks <= 0:
        return low
    if position <= 0:
        return low
    if position >= ticks:
        return high  # exactly, not a hair under
    t = position / ticks
    return math.exp(math.log(low) + t * (math.log(high) - math.log(low)))


def label(scale: float) -> str:
    """'120%'; small scales keep no decimals either."""
    return f"{round(scale * 100)}%"


def is_fit(scale: float, fit: float | None) -> bool:
    """True when ``scale`` is (as good as) the fitted one."""
    return bool(fit) and abs(scale / fit - 1) < 0.005
