"""Genre-classification dataset: librosa features, genre_top labels, artist groups."""
import logging
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from fma_loader import load_subset
from preprocess import drop_non_finite

log = logging.getLogger(__name__)


@dataclass
class Dataset:
    x: pd.DataFrame      # (n, 518) raw librosa features, index = track_id
    y: np.ndarray        # genre_top
    groups: np.ndarray   # artist name: the unit that must not leak across folds
    split: np.ndarray    # FMA's own training/validation/test column (reference only)


def build_dataset(features: pd.DataFrame, tracks: pd.DataFrame) -> Dataset:
    """Align features and tracks.csv rows; drop NaN/inf rows and unlabelled tracks."""
    features = drop_non_finite(features)
    tracks = tracks.loc[features.index]
    labelled = tracks["track", "genre_top"].notna().to_numpy()
    if not labelled.all():
        log.warning("dropping %d tracks without genre_top", int((~labelled).sum()))
    features, tracks = features.loc[labelled], tracks.loc[labelled]
    # artist name, not id, as in evaluate.py: 3 names in `small` have several ids,
    # merging them is the stricter choice against leakage
    return Dataset(
        x=features,
        y=tracks["track", "genre_top"].astype(str).to_numpy(),
        groups=tracks["artist", "name"].astype(str).to_numpy(),
        split=tracks["set", "split"].astype(str).to_numpy(),
    )


def load_dataset(data_dir: str, subset: str = "small", limit: Optional[int] = None) -> Dataset:
    features, tracks = load_subset(data_dir, subset, limit)
    ds = build_dataset(features, tracks)
    log.info("dataset: %d tracks, %d features, %d genres, %d artists",
             len(ds.y), ds.x.shape[1], len(set(ds.y)), len(set(ds.groups)))
    return ds
