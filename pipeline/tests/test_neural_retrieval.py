"""Retrieval metric contracts, artist isolation and checkpoint provenance."""
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from retrieval.metrics import METRICS, paired_artist_bootstrap, rank_fold, score_ranked_relevance


def test_retrieval_metrics_and_empty_denominators() -> None:
    scores = score_ranked_relevance(
        np.array([[False, True, False, True], [False] * 4, [False] * 4]),
        np.array([4, 4, 0]), np.array([2, 0, 0]),
    )
    row = dict(zip(METRICS, scores[0]))
    assert row["same_genre@1"] == 0
    assert row["same_genre@5"] == 0.5
    assert row["recall@5"] == 1
    assert row["mrr"] == 0.5
    assert row["ndcg@10"] == pytest.approx((1 / np.log2(3) + 1 / np.log2(5)) / (1 + 1 / np.log2(3)))
    assert np.all(scores[1, :3] == 0)  # a nonempty gallery with no relevant tracks
    assert np.isnan(scores[1, 3:]).all()
    assert np.isnan(scores[2]).all()


def test_rank_masks_artists_before_top_k_and_breaks_ties_by_track_id() -> None:
    tracks = np.array([50, 40, 30, 20, 10])
    artists = np.array(["A", "A", "B", "C", "D"])
    genres = np.array(["Rock", "Rock", "Rock", "Pop", "Rock"])
    vectors = np.array([[1, 0], [1, 0], [0, 1], [1, 1], [0, 1]], dtype=np.float32)
    result = rank_fold(vectors, tracks, genres, artists, seed=42, chunk=2)
    assert tracks[result.top_indices[0, :3]].tolist() == [20, 10, 30]
    assert result.n_candidates[0] == 3
    assert result.n_relevant[0] == 2
    assert result.metrics[0, METRICS.index("mrr")] == 0.5
    assert (result.top_indices[0, 3:] == -1).all()
    shuffled = rank_fold(None, tracks, genres, artists, seed=42, chunk=1)
    again = rank_fold(None, tracks, genres, artists, seed=42, chunk=5)
    np.testing.assert_array_equal(shuffled.top_indices, again.top_indices)
    np.testing.assert_array_equal(shuffled.n_relevant, result.n_relevant)
    for i, neighbors in enumerate(shuffled.top_indices):
        assert np.all(artists[neighbors[neighbors >= 0]] != artists[i])


def test_bootstrap_resamples_paired_artist_clusters_in_each_fold() -> None:
    artists = np.array(["A", "A", "B", "C", "C"])
    folds = np.array([0, 0, 0, 1, 1])
    deltas = np.array([1.0, 1.0, 0.0, 0.0, 0.0])[:, None]
    lower, upper = paired_artist_bootstrap(deltas, artists, folds, reps=2000, seed=12)
    # Within fold 0 two artist draws can select A twice. Both C queries always remain.
    assert lower[0] == 0
    assert upper[0] == pytest.approx(4 / 6)
    again = paired_artist_bootstrap(deltas, artists, folds, reps=2000, seed=12)
    np.testing.assert_array_equal([lower, upper], again)
    with pytest.raises(ValueError, match="exactly one fold"):
        paired_artist_bootstrap(deltas, artists, np.array([0, 1, 0, 1, 1]), reps=10, seed=12)


def test_manifest_rejects_bad_outer_split_and_changed_data() -> None:
    pytest.importorskip("torch")
    from classifier.baseline import make_cv
    from classifier.data import Dataset
    from retrieval.benchmark import validate_manifest

    x = np.arange(60, dtype="<f8").reshape(20, 3)
    y = np.tile(["Rock", "Pop"], 10)
    artists = np.repeat([f"artist-{i}" for i in range(10)], 2)
    ds = Dataset(pd.DataFrame(x, index=np.arange(100, 120)), y, artists, np.full(20, "test"))
    splits = list(make_cv("group_artist").split(x, y, artists))
    manifest = {
        "model": "mlp-selected", "subset": "small",
        "outer": {"cv": "GroupKFold(artist)", "n_splits": 5, "random_state": 42},
        "track_id": ds.x.index.tolist(), "y_true": y.tolist(), "artist": artists.tolist(),
        "features_sha256": hashlib.sha256(x.tobytes()).hexdigest(), "oof_pred": y.tolist(),
        "folds": [{"fold": i, "test_index": test.tolist(), "test_artists_in_train": 0,
                   "test_artists_in_tuning": 0} for i, (_, test) in enumerate(splits)],
    }
    validated = validate_manifest(ds, x, manifest)
    for train, test in validated:
        assert not set(artists[train]) & set(artists[test])
    with pytest.raises(ValueError, match="features_sha256"):
        validate_manifest(ds, x + 1, manifest)
    manifest["folds"][0]["test_index"] = splits[1][1].tolist()
    with pytest.raises(ValueError, match="test indices"):
        validate_manifest(ds, x, manifest)


def test_encoder_requires_outer_train_scaler_and_returns_aligned_dimensions(tmp_path: Path) -> None:
    torch = pytest.importorskip("torch")
    from classifier.mlp import FeatureScaler, FittedMLP, GenreMLP, save_checkpoint
    from preprocess import fit_preprocessor
    from retrieval.benchmark import encode, verified_encoder

    torch.manual_seed(42)
    rng = np.random.default_rng(42)
    x_train = rng.normal(size=(80, 65))
    x_test = rng.normal(100, size=(5, 65))
    columns = tuple(("feature", "mean", str(i)) for i in range(65))
    model = FittedMLP(GenreMLP(65, 2), FeatureScaler.fit(x_train), ("Pop", "Rock"))
    relative = "checkpoints/mlp-strong/fold-0/refit.pt"
    manifest = {
        "folds": [{"checkpoint": relative, "params": {"profile": "strong"}}],
        "config": {"profiles": {"strong": {}}},
        "oof_pred": [*model.predict(x_train), *model.predict(x_test)],
    }
    save_checkpoint(tmp_path / relative, model, columns, 42)
    test = np.arange(len(x_train), len(x_train) + len(x_test))
    fitted, _, _ = verified_encoder(tmp_path, manifest, 0, columns, x_train, x_test, test)
    pre, _ = fit_preprocessor(x_train, 64)
    encoded = encode(pre, fitted, x_test)
    assert {name: x.shape for name, x in encoded.items()} == {
        "normalized": (5, 65), "pca": (5, 64), "mlp": (5, 64),
    }
    np.testing.assert_array_equal(encoded["mlp"], encode(pre, fitted, x_test)["mlp"])
    np.testing.assert_allclose(pre.scaler.mean_, x_train.mean(axis=0))
    with pytest.raises(ValueError, match="outer train"):
        verified_encoder(tmp_path, manifest, 0, columns, np.vstack([x_train, x_test]), x_test, test)
    manifest["oof_pred"][-1] = "unknown"
    with pytest.raises(ValueError, match="do not match"):
        verified_encoder(tmp_path, manifest, 0, columns, x_train, x_test, test)
