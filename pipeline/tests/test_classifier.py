"""Baseline classifier: dataset assembly and the two CV schemes, on synthetic data."""
import numpy as np
import pandas as pd
import pytest

from classifier.baseline import SCHEMES, artist_overlap, evaluate_scheme, make_cv, make_model, summary_table
from classifier.data import build_dataset


def _artist_data(n_artists=40, per_artist=10, seed=0):
    """Each artist has its own feature offset ("album sound") and one genre.

    Genre signal is weak, artist signal is strong: a model can score well on a
    random split by memorising artists, and must do worse on unseen artists.
    """
    rng = np.random.RandomState(seed)
    genres = np.array(["A", "B", "C", "D"])
    x, y, groups = [], [], []
    for a in range(n_artists):
        g = a % len(genres)
        centre = rng.normal(scale=3.0, size=20)
        centre[g] += 0.5
        x.append(centre + rng.normal(scale=0.3, size=(per_artist, 20)))
        y += [genres[g]] * per_artist
        groups += ["artist%d" % a] * per_artist
    return np.vstack(x), np.array(y), np.array(groups)


def test_group_cv_keeps_artists_apart():
    x, y, groups = _artist_data()
    assert artist_overlap(make_cv("group_artist"), x, y, groups) == [0.0] * 5
    assert min(artist_overlap(make_cv("random"), x, y, groups)) > 0.9


def test_random_split_is_optimistic_when_artists_leak():
    x, y, groups = _artist_data()
    scores = {s: np.mean(evaluate_scheme(make_model(), x, y, groups, s)["test_f1_macro"])
              for s in SCHEMES}
    assert scores["random"] > 0.9
    assert scores["group_artist"] < scores["random"] - 0.3


def test_evaluate_scheme_shape_and_table():
    x, y, groups = _artist_data()
    r = evaluate_scheme(make_model(), x, y, groups, "group_artist", n_splits=4)
    assert len(r["test_f1_macro"]) == len(r["train_f1_macro"]) == 4
    assert set(r["per_genre_f1"]) == {"A", "B", "C", "D"}
    assert "group_artist" in summary_table([r])
    with pytest.raises(ValueError):
        make_cv("kfold")


def test_build_dataset_drops_nan_and_unlabelled():
    feat_cols = pd.MultiIndex.from_tuples([("mfcc", "mean", "01"), ("mfcc", "mean", "02")])
    features = pd.DataFrame([[0.1, 0.2], [np.nan, 0.3], [0.4, 0.5], [0.6, 0.7]],
                            index=[2, 3, 5, 10], columns=feat_cols)
    track_cols = pd.MultiIndex.from_tuples(
        [("track", "genre_top"), ("artist", "name"), ("set", "split")])
    tracks = pd.DataFrame([["Rock", "AWOL", "training"], ["Pop", "AWOL", "training"],
                           [np.nan, "Kurt", "test"], ["Folk", "Kurt", "test"]],
                          index=[2, 3, 5, 10], columns=track_cols)
    ds = build_dataset(features, tracks)
    assert list(ds.x.index) == [2, 10]
    assert list(ds.y) == ["Rock", "Folk"]
    assert list(ds.groups) == ["AWOL", "Kurt"]
