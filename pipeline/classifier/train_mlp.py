"""Train regularization profiles in nested artist-grouped CV on FMA Small."""
import argparse
import hashlib
import json
import logging
import platform
import random
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median_low
from time import perf_counter
from typing import Dict, List, Optional, Tuple

import numpy as np
import sklearn
import torch
from sklearn.metrics import f1_score
from threadpoolctl import threadpool_limits
from torch import nn

from classifier.data import load_dataset
from classifier.mlp import FeatureScaler, FittedMLP, GenreMLP, save_checkpoint
from classifier.nested import INNER_SEED, OUTPUT_DIR, Tuned, inner_cv, nested_cv_many, summarize
from preprocess import RANDOM_STATE

log = logging.getLogger("classifier")
DEFAULT_CONFIG = Path(__file__).with_name("mlp_config.json")
MODEL_PREFIX = "mlp-"
SELECTED = MODEL_PREFIX + "selected"


@dataclass(frozen=True)
class Regularization:
    dropout: float
    weight_decay: float

    def __post_init__(self) -> None:
        if not 0 <= self.dropout < 1 or self.weight_decay < 0:
            raise ValueError("dropout must be in [0, 1) and weight_decay must be non-negative")


@dataclass(frozen=True)
class TrainingConfig:
    hidden_sizes: List[int]
    embedding_size: int
    learning_rate: float
    batch_size: int
    max_epochs: int
    patience: int
    inner_folds: int
    seed: int
    threads: int
    profiles: Dict[str, Regularization]

    def __post_init__(self) -> None:
        sizes = [*self.hidden_sizes, self.embedding_size, self.batch_size,
                 self.max_epochs, self.patience, self.threads]
        if min(sizes) < 1 or self.inner_folds < 2 or self.learning_rate <= 0 or self.seed < 0:
            raise ValueError("invalid MLP sizes, training parameters or seed")
        if not self.profiles or any(
            not name or not name.isascii() or not name.isalnum() or name == "selected"
            for name in self.profiles
        ):
            raise ValueError("use nonempty alphanumeric names for regularization profiles")


@dataclass(frozen=True)
class PreparedFold:
    scaler: FeatureScaler
    train_x: torch.Tensor
    train_y: torch.Tensor
    validation: Optional[Tuple[torch.Tensor, torch.Tensor]]


def prepare_fold(
    x: np.ndarray, y: np.ndarray, groups: np.ndarray, train: np.ndarray,
    validation: Optional[np.ndarray] = None,
) -> PreparedFold:
    if validation is not None and set(groups[train]).intersection(groups[validation]):
        raise ValueError("inner train and validation artists overlap")
    scaler = FeatureScaler.fit(x[train])
    valid = None
    if validation is not None:
        valid = (scaler.transform(x[validation]), torch.as_tensor(y[validation], dtype=torch.long))
    return PreparedFold(scaler, scaler.transform(x[train]),
                        torch.as_tensor(y[train], dtype=torch.long), valid)


@dataclass
class TrainingRun:
    fitted: FittedMLP
    best_epoch: int
    best_f1: float
    history: List[Dict[str, float]]


@torch.inference_mode()
def measure(
    model: GenreMLP, x: torch.Tensor, y: torch.Tensor, loss_fn: nn.Module,
) -> Tuple[float, float]:
    model.eval()
    logits = model(x)
    f1 = f1_score(y.numpy(), logits.argmax(dim=1).numpy(),
                  labels=range(model.n_classes), average="macro", zero_division=0)
    return loss_fn(logits, y).item(), float(f1)


def fit_mlp(
    data: PreparedFold, classes: Tuple[str, ...], config: TrainingConfig,
    regularization: Regularization, seed: int, epochs: int,
) -> TrainingRun:
    torch.manual_seed(seed)
    generator = torch.Generator().manual_seed(seed)
    model = GenreMLP(data.train_x.shape[1], len(classes), config.hidden_sizes,
                     config.embedding_size, regularization.dropout)
    optimizer = torch.optim.AdamW(model.parameters(), lr=config.learning_rate,
                                 weight_decay=regularization.weight_decay)
    loss_fn = nn.CrossEntropyLoss()
    best_epoch, best_f1, best_state = epochs, -1.0, None
    history = []
    for epoch in range(1, epochs + 1):
        model.train()
        order = torch.randperm(len(data.train_y), generator=generator)
        for indices in order.split(config.batch_size):
            optimizer.zero_grad(set_to_none=True)
            loss = loss_fn(model(data.train_x[indices]), data.train_y[indices])
            loss.backward()
            optimizer.step()

        if data.validation is not None:
            train_loss, train_f1 = measure(model, data.train_x, data.train_y, loss_fn)
            val_loss, val_f1 = measure(model, *data.validation, loss_fn)
            history.append({"epoch": epoch, "train_loss": train_loss, "train_f1_macro": train_f1,
                            "val_loss": val_loss, "val_f1_macro": val_f1})
            if val_f1 > best_f1:
                best_epoch, best_f1, best_state = epoch, val_f1, deepcopy(model.state_dict())
            if epoch - best_epoch >= config.patience:
                break
    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()
    return TrainingRun(FittedMLP(model, data.scaler, classes), best_epoch, best_f1, history)


def tune_fold(
    fold: int, x: np.ndarray, y: np.ndarray, groups: np.ndarray, config: TrainingConfig,
    columns: Tuple[Tuple[str, ...], ...], output: Path,
) -> Dict[str, Tuned]:
    classes, labels = np.unique(y, return_inverse=True)
    label_order = tuple(map(str, classes))
    splits = list(inner_cv(config.inner_folds).split(x, labels, groups))
    inner_groups = [(sorted(set(groups[train])), sorted(set(groups[val]))) for train, val in splits]
    inner_data = [prepare_fold(x, labels, groups, train, val) for train, val in splits]
    full_train = prepare_fold(x, labels, groups, np.arange(len(y)))
    variants = {}
    for name, regularization in config.profiles.items():
        t0 = perf_counter()
        profile = MODEL_PREFIX + name
        folder = Path("checkpoints") / profile / f"fold-{fold}"
        inner_results = []
        for i, data in enumerate(inner_data):
            # Match initialization and minibatch permutation across regularization profiles.
            seed = config.seed + 1000 * fold + i
            run = fit_mlp(data, label_order, config, regularization, seed, config.max_epochs)
            checkpoint = folder / f"inner-{i}.pt"
            save_checkpoint(output / checkpoint, run.fitted, columns, run.best_epoch)
            inner_results.append({
                "seed": seed, "best_epoch": run.best_epoch, "best_f1_macro": run.best_f1,
                "history": run.history, "checkpoint": checkpoint.as_posix(),
                "n_train": len(data.train_y), "n_validation": len(splits[i][1]),
            })

        tuning_seconds = perf_counter() - t0
        # Freeze the epoch budget using only inner validation before fitting on all outer train.
        epochs = median_low(result["best_epoch"] for result in inner_results)
        score = float(np.mean([result["best_f1_macro"] for result in inner_results]))
        t0 = perf_counter()
        seed = config.seed + 1000 * fold + len(splits)
        refit = fit_mlp(full_train, label_order, config, regularization, seed, epochs)
        checkpoint = folder / "refit.pt"
        save_checkpoint(output / checkpoint, refit.fitted, columns, epochs)
        variants[profile] = Tuned(
            model=refit.fitted, params={"profile": name, **asdict(regularization), "epochs": epochs},
            inner_f1=score, inner_groups=inner_groups,
            details={"refit_seed": seed, "checkpoint": checkpoint.as_posix(),
                     "inner_training": inner_results, "tuning_seconds": tuning_seconds,
                     "refit_seconds": perf_counter() - t0},
        )
        log.info("fold %d %s: inner F1 %.3f, refit %d epochs (%.1fs tuning)",
                 fold, profile, score, epochs, tuning_seconds)

    # This choice is committed before the caller can evaluate any model on outer test data.
    chosen = max(variants.values(), key=lambda variant: variant.inner_f1)
    variants[SELECTED] = chosen
    return variants


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--data-dir", type=Path, default=Path("~/data/fma/fma_metadata").expanduser())
    parser.add_argument("--output-dir", type=Path, default=Path(OUTPUT_DIR) / "pytorch-genre")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raw = json.loads(args.config.read_text())
    raw["profiles"] = {name: Regularization(**values) for name, values in raw["profiles"].items()}
    config = TrainingConfig(**raw)
    random.seed(config.seed)
    np.random.seed(config.seed)
    torch.set_num_threads(config.threads)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)

    ds = load_dataset(str(args.data_dir))
    x = np.ascontiguousarray(ds.x.to_numpy(dtype="<f8"))
    columns = tuple(ds.x.columns)
    start = perf_counter()
    with threadpool_limits(limits=config.threads):
        variants = nested_cv_many(
            x, ds.y, ds.groups,
            lambda fold, x, y, groups: tune_fold(fold, x, y, groups, config, columns, args.output_dir),
        )
    wall_seconds = perf_counter() - start
    common = {
        "subset": "small", "n_tracks": len(ds.y), "n_features": x.shape[1],
        "features_sha256": hashlib.sha256(x.tobytes()).hexdigest(),
        "track_id": ds.x.index.tolist(), "y_true": ds.y.tolist(), "artist": ds.groups.tolist(),
        "outer": {"cv": "GroupKFold(artist)", "n_splits": 5, "random_state": RANDOM_STATE},
        "inner": {"cv": "GroupKFold(artist)", "n_splits": config.inner_folds, "random_state": INNER_SEED},
        "config": asdict(config), "wall_seconds_all_mlp_profiles": wall_seconds,
        "runtime": {"python": platform.python_version(), "os": platform.platform(),
                    "torch": str(torch.__version__), "numpy": np.__version__, "sklearn": sklearn.__version__},
    }
    for name, result in variants.items():
        folds = result["folds"]
        summary = summarize(folds)
        seconds = sum(f["tuning_seconds"] + f["refit_seconds"] for f in folds)
        if name == SELECTED:
            seconds = sum(f["tuning_seconds"] for n, r in variants.items() if n != SELECTED for f in r["folds"])
            seconds += sum(f["refit_seconds"] for f in folds)
        for fold in folds:
            fold.pop("inner_groups")
        path = args.output_dir / f"{name}.json"
        path.write_text(json.dumps({**common, "model": name, "summary": summary, "seconds": seconds,
                                    "folds": folds, "oof_pred": result["oof_pred"]}, ensure_ascii=False))
        log.info("%s: F1 %.3f ± %.3f, %.1fs training and checkpointing",
                 name, summary["test_f1_macro_mean"], summary["test_f1_macro_std"], seconds)


if __name__ == "__main__":
    main()
