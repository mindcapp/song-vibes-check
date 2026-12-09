"""Exact within-fold retrieval and query-level metrics for binary genre relevance."""
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np

from evaluate import _unit

CUTOFFS = (1, 5, 10)
METRICS = (
    *(f"same_genre@{k}" for k in CUTOFFS),
    *(f"recall@{k}" for k in CUTOFFS),
    "mrr",
    *(f"ndcg@{k}" for k in CUTOFFS),
)


@dataclass
class Ranking:
    metrics: np.ndarray
    top_indices: np.ndarray
    top_cosines: Optional[np.ndarray]
    n_candidates: np.ndarray
    n_relevant: np.ndarray


def score_ranked_relevance(
    hits: np.ndarray, n_candidates: np.ndarray, n_relevant: np.ndarray,
) -> np.ndarray:
    """Compute precision-type SameGenre, recall, full MRR and nDCG on filtered ranks."""
    discount = 1.0 / np.log2(np.arange(2, max(CUTOFFS) + 2))
    ideal = np.r_[0.0, np.cumsum(discount)]
    values = {}
    for k in CUTOFFS:
        retrieved = hits[:, :k]
        count = retrieved.sum(axis=1)
        available = np.minimum(k, n_candidates)
        values[f"same_genre@{k}"] = count / np.where(available, available, np.nan)
        values[f"recall@{k}"] = count / np.where(n_relevant, n_relevant, np.nan)
        values[f"ndcg@{k}"] = (retrieved @ discount[:retrieved.shape[1]]) / np.where(
            n_relevant, ideal[np.minimum(k, n_relevant)], np.nan,
        )
    has_hit = hits.any(axis=1)
    first_hit = hits.argmax(axis=1) + 1
    values["mrr"] = np.where(n_relevant > 0, np.where(has_hit, 1.0 / first_hit, 0.0), np.nan)
    return np.column_stack([values[name] for name in METRICS])


def rank_fold(
    vectors: Optional[np.ndarray], track_ids: np.ndarray, genres: np.ndarray,
    artists: np.ndarray, seed: int, chunk: int = 256,
) -> Ranking:
    """Each track is a query against the same fold. None gives a uniform random ranking."""
    n = len(track_ids)
    if n == 0 or len(np.unique(track_ids)) != n or len(genres) != n or len(artists) != n:
        raise ValueError("expected unique tracks with aligned genres and artists")
    if vectors is not None and (vectors.ndim != 2 or len(vectors) != n or not np.isfinite(vectors).all()):
        raise ValueError("invalid retrieval vectors")
    gallery = np.argsort(track_ids, kind="stable")  # deterministic ties by ascending track ID
    unit = None if vectors is None else _unit(vectors)
    rng = np.random.default_rng(seed)
    top_k = min(max(CUTOFFS), n)
    scores = np.empty((n, len(METRICS)))
    top = np.empty((n, top_k), dtype=np.int64)
    cosines = None if unit is None else np.empty((n, top_k), dtype=np.float32)
    n_candidates, n_relevant = np.empty(n, dtype=int), np.empty(n, dtype=int)
    for start in range(0, n, chunk):
        rows = slice(start, min(start + chunk, n))
        eligible = (artists[rows, None] != artists[gallery]) & (track_ids[rows, None] != track_ids[gallery])
        relevant = eligible & (genres[rows, None] == genres[gallery])
        similarities = (rng.random(eligible.shape) if unit is None else unit[rows] @ unit[gallery].T)
        similarities[~eligible] = -np.inf
        order = np.argsort(-similarities, axis=1, kind="stable")
        hits = np.take_along_axis(relevant, order, axis=1)
        n_candidates[rows], n_relevant[rows] = eligible.sum(axis=1), relevant.sum(axis=1)
        scores[rows] = score_ranked_relevance(hits, n_candidates[rows], n_relevant[rows])
        top_order = order[:, :top_k]
        valid = np.take_along_axis(eligible, top_order, axis=1)
        top[rows] = np.where(valid, gallery[top_order], -1)
        if cosines is not None:
            cosines[rows] = np.where(valid, np.take_along_axis(similarities, top_order, axis=1), np.nan)
    return Ranking(scores, top, cosines, n_candidates, n_relevant)


def paired_artist_bootstrap(
    scores: np.ndarray, artists: np.ndarray, folds: np.ndarray, reps: int, seed: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """Resample query artists within each fold with common draws for every paired metric."""
    if len(artists) != len(scores) or len(folds) != len(scores) or reps < 1:
        raise ValueError("invalid input for artist bootstrap")
    _, groups = np.unique(artists, return_inverse=True)
    for group in np.unique(groups):
        if len(set(folds[groups == group])) != 1:
            raise ValueError("bootstrap artist must belong to exactly one fold")
    rng = np.random.default_rng(seed)
    totals = np.zeros((reps, scores.shape[1]))
    counts = np.zeros_like(totals)
    for fold in np.unique(folds):
        mask = folds == fold
        names, inverse = np.unique(artists[mask], return_inverse=True)
        values = scores[mask]
        artist_total = np.zeros((len(names), values.shape[1]))
        artist_count = np.zeros_like(artist_total)
        np.add.at(artist_total, inverse, np.nan_to_num(values, nan=0.0))
        np.add.at(artist_count, inverse, np.isfinite(values))
        weights = rng.multinomial(len(names), np.full(len(names), 1.0 / len(names)), size=reps)
        totals += weights @ artist_total
        counts += weights @ artist_count
    estimates = totals / np.where(counts, counts, np.nan)
    return tuple(np.nanpercentile(estimates, [2.5, 97.5], axis=0))
