"""Nested CV: outer test folds never reach hyper-parameter tuning; folds are disjoint by artist."""
import numpy as np
import pytest

from classifier.nested import Tuned, feature_group_importance, nested_cv, summarize, tune_logreg
from tests.test_classifier import _artist_data


def _with_row_ids(x):
    """Append the row number as the last column so a tuner can report what it saw."""
    return np.hstack([x, np.arange(len(x))[:, None]])


class RecordingTuner:
    """Wraps the real LogReg tuner and records every row and artist it receives."""

    def __init__(self):
        self.inner = tune_logreg(cs=(0.01, 1.0), inner_splits=3)
        self.seen_rows, self.tuned = [], []

    def __call__(self, x, y, groups):
        self.seen_rows.append(set(x[:, -1].astype(int)))
        tuned = self.inner(x[:, :-1], y, groups)
        self.tuned.append(tuned)
        return Tuned(model=_DropLast(tuned.model), params=tuned.params,
                     inner_f1=tuned.inner_f1, inner_groups=tuned.inner_groups)


class _DropLast:
    def __init__(self, model):
        self.model = model

    def predict(self, x):
        return self.model.predict(x[:, :-1])


def test_outer_test_rows_never_reach_tuning():
    x, y, groups = _artist_data()
    tuner = RecordingTuner()
    res = nested_cv(_with_row_ids(x), y, groups, tuner)
    assert len(res["folds"]) == len(tuner.seen_rows) == 5
    all_test = set()
    for fold, seen in zip(res["folds"], tuner.seen_rows):
        test = set(fold["test_index"])
        assert not seen & test                       # no test row given to the tuner
        assert seen | test == set(range(len(y)))     # train + test cover everything
        assert fold["test_artists_in_tuning"] == 0
        all_test |= test
    assert all_test == set(range(len(y)))            # every row is predicted out-of-fold once


def test_folds_disjoint_by_artist_outer_and_inner():
    x, y, groups = _artist_data()
    res = nested_cv(x, y, groups, tune_logreg(cs=(0.01, 1.0), inner_splits=3))
    for fold in res["folds"]:
        test_artists = set(groups[fold["test_index"]])
        train_artists = set(groups) - test_artists
        assert fold["test_artists_in_train"] == 0
        assert len(fold["inner_groups"]) == 3
        for fit_g, val_g in fold["inner_groups"]:
            assert not set(fit_g) & set(val_g)             # inner folds disjoint by artist
            assert set(fit_g) | set(val_g) == train_artists  # inner CV uses the outer train only


def test_nested_logreg_picks_from_grid_and_summarizes():
    x, y, groups = _artist_data()
    res = nested_cv(x, y, groups, tune_logreg(cs=(1e-3, 1.0), inner_splits=3))
    assert {f["params"]["C"] for f in res["folds"]} <= {1e-3, 1.0}
    assert len(res["oof_pred"]) == len(y) and set(res["oof_pred"]) <= set(y)
    s = summarize(res["folds"])
    assert s["gap_train_test"] == pytest.approx(s["train_f1_macro_mean"] - s["test_f1_macro_mean"])


def test_feature_group_importance_sums_by_librosa_feature():
    class Fake:
        def get_feature_importance(self):
            return np.array([10.0, 30.0, 60.0])
    cols = [("mfcc", "mean", "01"), ("mfcc", "std", "01"), ("zcr", "mean", "01")]
    imp = feature_group_importance([Fake(), Fake()], cols)
    assert list(imp["by_feature"]) == ["zcr", "mfcc"]
    assert imp["by_feature"]["mfcc"] == {"total": 40.0, "n_columns": 2, "per_column": 20.0}
    assert imp["by_statistic"] == {"mean": 70.0, "std": 30.0}

