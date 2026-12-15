# -*- coding: utf-8 -*-
"""确定性随机：同一个 (seed, 日期, 时段, 盐) 永远得到同一串随机数。

为什么不用全局 random：
- 离线追平要求「补算过去」与「当初实时算」结果完全一致；
- 同一个世界可以被完整重放，用于排障与「如果当初…」对比；
- 多线程/多入口（聊天触发、WebUI 轮询、定时 tick）同时推进也不会互相扰动。

用法：
    r = rng_for(state.meta.seed, "2026-12-14", "period_3", "event")
    if r.random() < 0.3: ...
"""
from __future__ import annotations

import hashlib
import random
from typing import Iterable, List, Sequence, Tuple, TypeVar

T = TypeVar("T")


def seed_int(*parts: object) -> int:
    """把任意若干段拼成稳定的 64bit 种子（跨进程、跨平台一致）。"""
    h = hashlib.blake2b(digest_size=8)
    for p in parts:
        h.update(str(p).encode("utf-8"))
        h.update(b"\x1f")
    return int.from_bytes(h.digest(), "big")


def rng_for(*parts: object) -> random.Random:
    """按语义坐标取一个独立的随机流。"""
    return random.Random(seed_int(*parts))


# ---------------------------------------------------------------- 采样助手

def chance(r: random.Random, p: float) -> bool:
    return r.random() < p


def choice(r: random.Random, seq: Sequence[T]) -> T:
    """空序列会抛 IndexError——调用方先保证非空，避免静默返回 None。"""
    return seq[r.randrange(len(seq))]


def weighted(r: random.Random, pairs: Iterable[Tuple[T, float]]) -> T:
    """按权重抽一个。权重非正的条目会被跳过；全为 0 时退化为等概率。"""
    items: List[Tuple[T, float]] = [(v, max(0.0, float(w))) for v, w in pairs]
    if not items:
        raise ValueError("weighted() 需要至少一个候选")
    total = sum(w for _, w in items)
    if total <= 0:
        return items[r.randrange(len(items))][0]
    roll = r.random() * total
    acc = 0.0
    for v, w in items:
        acc += w
        if roll < acc:
            return v
    return items[-1][0]


def jitter(r: random.Random, lo: float, hi: float) -> float:
    return lo + (hi - lo) * r.random()


def gauss(r: random.Random, mu: float, sd: float, lo: float = None, hi: float = None) -> float:
    v = r.gauss(mu, sd)
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def sample_k(r: random.Random, seq: Sequence[T], k: int) -> List[T]:
    seq = list(seq)
    k = max(0, min(k, len(seq)))
    return r.sample(seq, k)


def shuffled(r: random.Random, seq: Sequence[T]) -> List[T]:
    out = list(seq)
    r.shuffle(out)
    return out


__all__ = [
    "seed_int", "rng_for", "chance", "choice", "weighted", "jitter", "gauss",
    "sample_k", "shuffled",
]
