"""Tensor contracts, fold-local preprocessing and reproducible inference."""
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")

from classifier.mlp import FeatureScaler, FittedMLP, GenreMLP, load_checkpoint, save_checkpoint
from classifier.nested import nested_cv_many
from classifier.train_mlp import Regularization, TrainingConfig, fit_mlp, prepare_fold, tune_fold
from tests.test_classifier import _artist_data


@pytest.fixture
def config() -> TrainingConfig:
    torch.set_num_threads(1)
    return TrainingConfig([12, 8], 64, 0.001, 16, 3, 1, 2, 42, 1, {
        "weak": Regularization(0.0, 0.0), "strong": Regularization(0.5, 0.01),
    })


def test_logits_embedding_and_gradients() -> None:
    model = GenreMLP(15, 8)
    with torch.no_grad():
        model.classifier[-1].weight.zero_()
        model.classifier[-1].bias.copy_(torch.arange(8))
    features = torch.randn(4, 15)
    logits = model(features)
    assert logits.shape == (4, 8)
    assert torch.equal(logits[0], torch.arange(8, dtype=torch.float32))
    assert model.embed(features).shape == (4, 64)
    loss = torch.nn.CrossEntropyLoss()(logits, torch.arange(4))
    loss.backward()
    assert model.classifier[-1].bias.grad is not None
    with pytest.raises(ValueError, match="feature tensor"):
        model(torch.zeros(15))
    with pytest.raises(ValueError, match="feature tensor"):
        model(torch.zeros(4, 16))


def test_scaler_learns_only_from_inner_train() -> None:
    x = np.array([[0, 5], [2, 5], [1000, 5]], dtype=np.float64)
    y = np.array([0, 1, 0])
    groups = np.array(["a", "a", "b"])
    fold = prepare_fold(x, y, groups, np.array([0, 1]), np.array([2]))
    np.testing.assert_array_equal(fold.scaler.mean, [1, 5])
    np.testing.assert_array_equal(fold.scaler.scale, [1, 1])
    assert fold.train_x.dtype == torch.float32 and fold.train_y.dtype == torch.long
    assert fold.validation is not None
    assert fold.validation[0].tolist() == [[999.0, 0.0]]
    with pytest.raises(ValueError, match="artist"):
        prepare_fold(x, y, groups, np.array([0]), np.array([1]))
    with pytest.raises(ValueError, match="finite"):
        fold.scaler.transform(np.array([[np.inf, 0]]))


def test_early_stopping_restores_first_best(tmp_path: Path, config: TrainingConfig, monkeypatch) -> None:
    x, y, groups = _artist_data(per_artist=2)
    classes, labels = np.unique(y, return_inverse=True)
    label_order = tuple(map(str, classes))
    train, val = np.arange(60), np.arange(60, 80)
    data = prepare_fold(x, labels, groups, train, val)
    monkeypatch.setattr("classifier.train_mlp.measure", lambda *_args: (1.0, 0.5))
    stopped = fit_mlp(data, label_order, config, config.profiles["weak"], 100, 8)
    refit = fit_mlp(prepare_fold(x, labels, groups, train), label_order, config,
                   config.profiles["weak"], 100, 1)
    assert stopped.best_epoch == 1
    assert len(stopped.history) == 2  # the tie uses the earlier checkpoint
    np.testing.assert_array_equal(stopped.fitted.embed(x), refit.fitted.embed(x))
    path = tmp_path / "best.pt"
    columns = tuple(("feature", "mean", str(i)) for i in range(x.shape[1]))
    save_checkpoint(path, stopped.fitted, columns, stopped.best_epoch)
    restored, restored_columns = load_checkpoint(path)
    assert restored_columns == columns
    np.testing.assert_array_equal(restored.predict(x), stopped.fitted.predict(x))
    np.testing.assert_array_equal(restored.embed(x), stopped.fitted.embed(x))


def test_nested_mlp_uses_train_only_and_selects_by_inner(tmp_path: Path, config: TrainingConfig) -> None:
    x, y, groups = _artist_data(per_artist=2)
    columns = tuple(("feature", "mean", str(i)) for i in range(x.shape[1]))
    results = nested_cv_many(
        x, y, groups,
        lambda fold, x, y, groups: tune_fold(fold, x, y, groups, config, columns, tmp_path),
    )
    selected = results["mlp-selected"]
    for fold in selected["folds"]:
        k = fold["fold"]
        test = np.array(fold["test_index"])
        train = np.setdiff1d(np.arange(len(y)), test)
        test_artists = set(groups[test])
        for fit_groups, val_groups in fold["inner_groups"]:
            assert not set(fit_groups) & set(val_groups)
            assert not (set(fit_groups) | set(val_groups)) & test_artists
        assert fold["inner_f1_macro"] == max(
            results[f"mlp-{p}"]["folds"][k]["inner_f1_macro"] for p in config.profiles
        )
        model, _ = load_checkpoint(tmp_path / fold["checkpoint"])
        np.testing.assert_allclose(model.scaler.mean, FeatureScaler.fit(x[train]).mean)
        np.testing.assert_array_equal(model.predict(x[test]), np.asarray(selected["oof_pred"])[test])
        for (fit_groups, _), inner in zip(fold["inner_groups"], fold["inner_training"]):
            model, _ = load_checkpoint(tmp_path / inner["checkpoint"])
            np.testing.assert_allclose(model.scaler.mean, x[np.isin(groups, fit_groups)].mean(axis=0))
