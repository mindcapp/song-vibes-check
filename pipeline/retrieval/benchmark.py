"""Compare cosine retrieval spaces on the held-out artist folds of classifier PR #10."""
import argparse
import hashlib
import itertools
import json
import logging
import platform
from pathlib import Path
from time import perf_counter
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import sklearn
import torch
from threadpoolctl import threadpool_limits

from classifier.baseline import make_cv
from classifier.data import Dataset, load_dataset
from classifier.mlp import FittedMLP, FeatureScaler, load_checkpoint
from classifier.nested import OUTPUT_DIR
from preprocess import RANDOM_STATE, Preprocessor, fit_preprocessor
from retrieval.metrics import CUTOFFS, METRICS, Ranking, paired_artist_bootstrap, rank_fold

DIMENSIONS = 64
METHODS = ("random", "normalized", "pca", "mlp")
BOOTSTRAP_REPS = 2000
BOOTSTRAP_SEED = 2026
PLOT_FOLD = 0


def validate_manifest(
    ds: Dataset, x: np.ndarray, manifest: dict,
) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Accept only this dataset, original artist split and preselected PR #10 model."""
    expected = {
        "model": "mlp-selected", "subset": "small",
        "outer": {"cv": "GroupKFold(artist)", "n_splits": 5, "random_state": RANDOM_STATE},
        "track_id": ds.x.index.tolist(), "y_true": ds.y.tolist(), "artist": ds.groups.tolist(),
        "features_sha256": hashlib.sha256(x.tobytes()).hexdigest(),
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"PR #10 manifest mismatch: {key}")
    splits = list(make_cv("group_artist").split(x, ds.y, ds.groups))
    if len(manifest["folds"]) != len(splits) or len(manifest["oof_pred"]) != len(x):
        raise ValueError("incomplete PR #10 manifest")
    for k, (train, test) in enumerate(splits):
        record = manifest["folds"][k]
        if record["fold"] != k or record["test_index"] != test.tolist():
            raise ValueError(f"PR #10 fold {k}: test indices mismatch")
        if (set(ds.groups[train]).intersection(ds.groups[test])
                or record["test_artists_in_train"] or record["test_artists_in_tuning"]):
            raise ValueError(f"PR #10 fold {k}: artist overlap")
    return splits


def verified_encoder(
    root: Path, manifest: dict, fold: int, columns: tuple, x_train: np.ndarray,
    x_test: np.ndarray, test: np.ndarray,
) -> Tuple[FittedMLP, str, str]:
    record = manifest["folds"][fold]
    profile = record["params"]["profile"]
    prefix = f"checkpoints/mlp-{profile}/fold-{fold}/refit.pt"
    if record["checkpoint"] != prefix or profile not in manifest["config"]["profiles"]:
        raise ValueError(f"fold {fold}: expected the selected fold's refit checkpoint")
    path = root / prefix
    model, checkpoint_columns = load_checkpoint(path)
    if checkpoint_columns != columns or model.model.embedding_size != DIMENSIONS:
        raise ValueError(f"fold {fold}: checkpoint schema mismatch")
    expected = FeatureScaler.fit(x_train)
    if not (np.array_equal(model.scaler.mean, expected.mean)
            and np.array_equal(model.scaler.scale, expected.scale)):
        raise ValueError(f"fold {fold}: checkpoint scaler does not match outer train")
    if not np.array_equal(model.predict(x_test), np.asarray(manifest["oof_pred"])[test]):
        raise ValueError(f"fold {fold}: checkpoint predictions do not match PR #10 OOF")
    return model, prefix, hashlib.sha256(path.read_bytes()).hexdigest()


def encode(pre: Preprocessor, model: FittedMLP, x: np.ndarray) -> Dict[str, np.ndarray]:
    """Apply the same fitted transforms to every item in the requested partition."""
    spaces = {"normalized": pre.scaler.transform(x), "pca": pre.transform(x), "mlp": model.embed(x)}
    for name in ("pca", "mlp"):
        if spaces[name].shape != (len(x), DIMENSIONS):
            raise ValueError(f"{name}: expected {DIMENSIONS} dimensions")
    return spaces


def query_frame(
    name: str, fold: int, track_ids: np.ndarray, genres: np.ndarray, artists: np.ndarray,
    ranking: Ranking,
) -> pd.DataFrame:
    rows = pd.DataFrame(ranking.metrics, columns=METRICS)
    rows["method"], rows["fold"] = name, fold
    rows["track_id"], rows["genre"], rows["artist"] = track_ids, genres, artists
    rows["n_candidates"], rows["n_relevant"] = ranking.n_candidates, ranking.n_relevant
    for j in range(ranking.top_indices.shape[1]):
        neighbors = ranking.top_indices[:, j]
        rows[f"id@{j+1}"] = np.where(neighbors == -1, -1, track_ids[neighbors])
        if ranking.top_cosines is not None:
            rows[f"cosine@{j+1}"] = ranking.top_cosines[:, j]
    return rows


def summary_table(rows: pd.DataFrame, keys: List[str]) -> pd.DataFrame:
    grouped = rows.groupby(keys, sort=False)
    return grouped[list(METRICS)].mean().join(
        grouped.agg(queries=("track_id", "size"), no_candidates=("n_candidates", lambda n: (n == 0).sum()),
                    no_relevant=("n_relevant", lambda n: (n == 0).sum())),
    ).reset_index()


def comparisons(rows: pd.DataFrame) -> pd.DataFrame:
    aligned = [rows.loc[rows.method == name].sort_values("track_id") for name in METHODS]
    reference = aligned[0]
    for other in aligned[1:]:
        keys = ["track_id", "genre", "artist", "fold", "n_candidates", "n_relevant"]
        if not reference[keys].reset_index(drop=True).equals(other[keys].reset_index(drop=True)):
            raise ValueError("methods were scored on different queries or candidate pools")
    pairs = list(itertools.combinations(range(len(METHODS)), 2))
    values = [frame[list(METRICS)].to_numpy() for frame in aligned]
    deltas = np.column_stack([values[b] - values[a] for a, b in pairs])
    lower, upper = paired_artist_bootstrap(
        deltas, reference.artist.to_numpy(), reference.fold.to_numpy(), BOOTSTRAP_REPS, BOOTSTRAP_SEED,
    )
    mean = np.nanmean(deltas, axis=0)
    return pd.DataFrame([
        {"method": METHODS[b], "reference": METHODS[a], "metric": metric,
         "delta": delta, "low95": low, "high95": high}
        for ((a, b), metric), delta, low, high in zip(
            itertools.product(pairs, METRICS), mean, lower, upper,
        )
    ])


def run(data_dir: Path, source: Path, output: Path) -> None:
    start = perf_counter()
    manifest_path = source / "mlp-selected.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    ds = load_dataset(str(data_dir))
    x = np.ascontiguousarray(ds.x.to_numpy(dtype="<f8"))
    splits = validate_manifest(ds, x, manifest)
    ids = ds.x.index.to_numpy()
    rows, fold_details = [], []
    for fold, (train, test) in enumerate(splits):
        refit, checkpoint, digest = verified_encoder(source, manifest, fold, tuple(ds.x.columns),
                                                      x[train], x[test], test)
        # Reuse the production StandardScaler+PCA recipe with a fresh outer-train fit.
        pre, _ = fit_preprocessor(x[train], DIMENSIONS, scaler="standard")
        spaces = encode(pre, refit, x[test])
        if fold == PLOT_FOLD:
            train_spaces = encode(pre, refit, x[train])
            np.savez_compressed(output / "projection-input.npz", track_id=ids[test],
                                genre=ds.y[test].astype(str),
                                **{f"train_{k}": v for k, v in train_spaces.items()},
                                **{f"test_{k}": v for k, v in spaces.items()})
        for name in METHODS:
            result = rank_fold(spaces.get(name), ids[test], ds.y[test], ds.groups[test],
                               seed=RANDOM_STATE + fold)
            rows.append(query_frame(name, fold, ids[test], ds.y[test], ds.groups[test], result))
        fold_details.append({"fold": fold, "n_train": len(train), "n_test": len(test),
                             "n_test_artists": len(set(ds.groups[test])), "checkpoint": checkpoint,
                             "checkpoint_sha256": digest, "mlp_params": manifest["folds"][fold]["params"],
                             "pca_explained_variance": float(pre.pca.explained_variance_ratio_.sum()),
                             "zero_vectors": {k: int((np.linalg.norm(v, axis=1) == 0).sum())
                                              for k, v in spaces.items()}})
        logging.info("scored fold %d (%d queries)", fold, len(test))
    queries = pd.concat(rows, ignore_index=True)
    by_fold = summary_table(queries, ["method", "fold"])
    summary = summary_table(queries, ["method"])
    macro = by_fold.groupby("method")[list(METRICS)].agg(["mean", lambda s: s.std(ddof=0)])
    macro.columns = [f"{metric}_{'mean' if agg == 'mean' else 'std'}" for metric, agg in macro.columns]
    summary = summary.join(macro, on="method")
    for filename, frame in (
        ("queries", queries), ("folds", by_fold), ("genres", summary_table(queries, ["method", "genre"])),
        ("fold-genres", summary_table(queries, ["method", "fold", "genre"])),
        ("summary", summary), ("paired-intervals", comparisons(queries)),
    ):
        frame.to_csv(output / f"{filename}.csv", index=False)
    description = {
        "dataset": {"tracks": len(x), "features": x.shape[1], "artists": len(set(ds.groups)),
                    "features_sha256": manifest["features_sha256"]},
        "outer": manifest["outer"], "cutoffs": CUTOFFS, "folds": fold_details,
        "projection_fold": PLOT_FOLD, "random_seed": RANDOM_STATE,
        "bootstrap": {"reps": BOOTSTRAP_REPS, "seed": BOOTSTRAP_SEED},
        "mlp_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "runtime": {"python": platform.python_version(), "platform": platform.platform(),
                    "torch": str(torch.__version__), "numpy": np.__version__, "sklearn": sklearn.__version__},
        "seconds": perf_counter() - start,
    }
    (output / "run.json").write_text(json.dumps(description, indent=2) + "\n")
    print(summary[["method", *METRICS]].to_string(index=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("~/data/fma/fma_metadata").expanduser())
    parser.add_argument("--source", type=Path, default=Path(OUTPUT_DIR) / "pytorch-genre")
    parser.add_argument("--output-dir", type=Path, default=Path(OUTPUT_DIR) / "neural-retrieval")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    with threadpool_limits(limits=2):
        run(args.data_dir, args.source, args.output_dir)


if __name__ == "__main__":
    main()
