"""Error analysis on out-of-fold predictions."""
import numpy as np
import pytest

from classifier.errors import analyse


def test_error_analysis_excludes_artist_only_from_scoring():
    res = {"y_true": ["I", "I", "I", "R", "R"], "oof_pred": ["R", "R", "I", "R", "I"],
           "artist": ["BDS", "BDS", "x", "y", "z"]}
    a = analyse(res, artist="BDS", genre="I")
    assert np.allclose(
        a["confusion_row_norm"], [[1 / 3, 2 / 3], [0.5, 0.5]], atol=1e-4)
    assert a["focus"]["excluded_tracks"] == 2
    assert a["focus"]["all_tracks"]["recall"] == pytest.approx(1 / 3)
    assert a["focus"]["without_artist"]["recall"] == 1.0
    assert a["focus"]["without_artist"]["support"] == 1
    assert a["focus"]["artist_predictions"] == {"R": 2}
