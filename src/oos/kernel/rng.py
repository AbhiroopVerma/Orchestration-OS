"""Common random numbers (CRN) via keyed random streams.

The problem with one global RNG: plan A and plan B make the simulator consume random numbers in a
different order, so "plan B was better" may just mean "plan B got luckier draws". With keyed streams
every *source of uncertainty* (a vessel's ETA, a crane's failure clock, a bundle's handling time)
owns an independent generator derived from ``(seed, key)``. Two plans simulated with the same seed
see the same world; only their decisions differ. Paired differences then have far lower variance.
"""

from __future__ import annotations

import hashlib
from collections.abc import Hashable

import numpy as np


def _key_words(key: tuple[Hashable, ...]) -> tuple[int, ...]:
    h = hashlib.blake2b(repr(key).encode(), digest_size=16).digest()
    return tuple(int.from_bytes(h[i : i + 4], "little") for i in range(0, 16, 4))


class Streams:
    """Factory of reproducible, independent generators keyed by arbitrary tuples.

    >>> s = Streams(7)
    >>> a = s.get("eta", "V01").normal()
    >>> b = Streams(7).get("eta", "V01").normal()
    >>> a == b
    True
    """

    def __init__(self, seed: int):
        self.seed = int(seed)
        self._cache: dict[tuple, np.random.Generator] = {}

    def get(self, *key: Hashable) -> np.random.Generator:
        g = self._cache.get(key)
        if g is None:
            ss = np.random.SeedSequence(entropy=self.seed, spawn_key=_key_words(key))
            g = np.random.default_rng(ss)
            self._cache[key] = g
        return g

    def fresh(self, *key: Hashable) -> np.random.Generator:
        """A new generator for ``key`` that ignores (and does not advance) the cached one."""
        ss = np.random.SeedSequence(entropy=self.seed, spawn_key=_key_words(key))
        return np.random.default_rng(ss)


def lognormal_from_mean_cv(rng: np.random.Generator, mean: float, cv: float, size=None):
    """Lognormal parameterised by its mean and coefficient of variation (more intuitive)."""
    if cv <= 0:
        return np.full(size, mean) if size is not None else mean
    sigma2 = np.log1p(cv * cv)
    mu = np.log(mean) - 0.5 * sigma2
    return rng.lognormal(mu, np.sqrt(sigma2), size)


def weibull_residual(rng: np.random.Generator, shape: float, scale: float, age: float) -> float:
    """Draw remaining life of a unit that has survived ``age`` (conditional Weibull, inverse CDF)."""
    u = rng.random()
    # S(t | age) = exp(-((t+age)/scale)^k + (age/scale)^k)  ->  solve S = u for t
    return scale * ((age / scale) ** shape - np.log(u)) ** (1.0 / shape) - age


def weibull_hazard(shape: float, scale: float, age: float) -> float:
    """Instantaneous hazard h(t) = k/λ (t/λ)^(k-1) (failures per unit time)."""
    age = max(age, 1e-9)
    return (shape / scale) * (age / scale) ** (shape - 1.0)


def weibull_prob_fail(shape: float, scale: float, age: float, window: float) -> float:
    """P(fail within the next ``window`` | survived to ``age``)."""
    return float(1.0 - np.exp(-(((age + window) / scale) ** shape) + (age / scale) ** shape))
