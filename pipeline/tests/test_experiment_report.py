"""Regression tests for the paired OOF comparison."""
from copy import deepcopy

import pytest

from classifier.experiment_report import check_alignment, summarize_model


def test_comparison_requires_aligned_artist_folds_and_valid_scores() -> None:
    reference = {
        "model": "logreg", "subset": "small", "track_id": [21, 22, 23, 24],
        "artist": ["A", "B", "C", "D"], "outer": {"n_splits": 2},
        "seconds": 1.0, "y_true": ["Rock", "Pop", "Rock", "Pop"],
        "oof_pred": ["Rock", "Rock", "Rock", "Pop"],
        "folds": [
            {"fold": i, "test_index": indices, "test_f1_macro": f1,
             "test_artists_in_train": 0, "test_artists_in_tuning": 0,
             "train_f1_macro": 1.0, "inner_f1_macro": 0.5, "params": {}}
            for i, (indices, f1) in enumerate([([0, 1], 1/3), ([2, 3], 1.0)])
        ],
    }
    check_alignment(reference, reference)
    summary = summarize_model(reference)
    assert summary["fold_summary"]["accuracy"] == {"mean": 0.75, "std": 0.25}
    assert summary["oof"]["per_genre"]["Rock"]["precision"] == pytest.approx(2/3)
    broken = deepcopy(reference)
    broken["folds"].reverse()
    with pytest.raises(ValueError, match="outer fold mismatch"):
        check_alignment(reference, broken)
    broken = deepcopy(reference)
    broken["artist"][2] = "A"
    with pytest.raises(ValueError, match="artist in more than one test fold"):
        check_alignment(broken, broken)
    broken = deepcopy(reference)
    broken["folds"][0]["test_f1_macro"] = 1.0
    with pytest.raises(ValueError, match="OOF F1"):
        summarize_model(broken)
