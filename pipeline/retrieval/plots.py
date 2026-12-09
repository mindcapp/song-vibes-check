"""Render held-out retrieval metrics and fixed, outer-train-fitted visual projections."""
import argparse
from pathlib import Path
from typing import Dict, Tuple

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from threadpoolctl import threadpool_limits

from evaluate import _unit
from preprocess import RANDOM_STATE

LABELS = {"random": "Random", "normalized": "Standardized 518D", "pca": "PCA 64D", "mlp": "MLP 64D"}
COLORS = ("#8b929b", "#279279", "#37649e", "#c45b42")
SPACES = ("normalized", "pca", "mlp")
UMAP_TRAIN_SIZE = 2000


def save(fig: plt.Figure, output: Path, name: str) -> None:
    fig.savefig(output / f"{name}.png", dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def benchmark_plots(run: Path, output: Path) -> None:
    scores = pd.read_csv(run / "summary.csv").set_index("method")
    folds = pd.read_csv(run / "folds.csv")
    intervals = pd.read_csv(run / "paired-intervals.csv")
    metrics = ["same_genre@5", "mrr", "ndcg@10"]
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.9), sharey=True, layout="constrained")
    for ax, metric in zip(axes, metrics):
        for i, (name, label) in enumerate(LABELS.items()):
            ax.scatter(folds.loc[folds.method == name, metric], [i] * 5, s=22, alpha=0.45, color=COLORS[i])
            ax.scatter(scores.loc[name, metric], i, s=48, marker="D", color=COLORS[i])
        ax.set_yticks(range(len(LABELS)), list(LABELS.values()))
        ax.set_title(metric)
        ax.set_xlim(0, 0.75)
        ax.grid(axis="x", alpha=0.25)
    axes[0].invert_yaxis()
    fig.suptitle("Artist-grouped retrieval · dots show folds · diamonds show pooled queries")
    save(fig, output, "retrieval-comparison")

    paired = intervals[(intervals.method == "mlp") & (intervals.reference == "pca")]
    paired = paired.set_index("metric").loc[["same_genre@1", "same_genre@5", "same_genre@10",
                                           "recall@10", "mrr", "ndcg@10"]]
    fig, ax = plt.subplots(figsize=(7.8, 3.5), layout="constrained")
    ax.axvline(0, color="#555555", linewidth=1)
    ax.errorbar(paired.delta * 100, paired.index,
                xerr=np.vstack([paired.delta - paired.low95, paired.high95 - paired.delta]) * 100,
                fmt="D", color=COLORS[-1], capsize=4)
    ax.invert_yaxis()
    ax.set_xlabel("MLP − PCA (percentage points)")
    ax.set_title("Paired differences with 95% query-artist bootstrap intervals")
    ax.grid(axis="x", alpha=0.25)
    save(fig, output, "retrieval-intervals")

    genres = pd.read_csv(run / "genres.csv").pivot(index="genre", columns="method", values="same_genre@5")
    fig, ax = plt.subplots(figsize=(9, 4), layout="constrained")
    for i, (name, label) in enumerate(LABELS.items()):
        ax.scatter(genres[name], genres.index, color=COLORS[i], label=label, s=37)
    ax.invert_yaxis()
    ax.set_xlim(0, 0.8)
    ax.set_xlabel("SameGenre@5")
    ax.grid(axis="x", alpha=0.25)
    ax.legend(loc="lower right", fontsize=8)
    ax.set_title("SameGenre@5 by query genre")
    save(fig, output, "retrieval-genres")


def project(train: np.ndarray, test: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Fit visual reducers on outer train and return outer-test coordinates."""
    from umap import UMAP

    train, test = _unit(train), _unit(test)
    pca = PCA(n_components=2, random_state=RANDOM_STATE).fit(train)
    subset = np.random.default_rng(RANDOM_STATE).choice(
        len(train), size=min(UMAP_TRAIN_SIZE, len(train)), replace=False,
    )
    umap = UMAP(n_components=2, n_neighbors=15, min_dist=0.1, metric="cosine", n_jobs=1,
                random_state=RANDOM_STATE, transform_seed=RANDOM_STATE).fit(train[subset])
    return pca.transform(test), umap.transform(test)


def projection_plot(run: Path, output: Path) -> None:
    projections: Dict[str, np.ndarray] = {}
    with np.load(run / "projection-input.npz", allow_pickle=False) as data:
        genres = data["genre"]
        track_ids = data["track_id"]
        for name in SPACES:
            print(f"Projecting {name}", flush=True)
            pca, umap = project(data[f"train_{name}"], data[f"test_{name}"])
            projections[f"{name}_PCA"] = pca
            projections[f"{name}_UMAP"] = umap
    fig, axes = plt.subplots(2, 3, figsize=(11.5, 6.8), layout="constrained")
    cmap = plt.get_cmap("tab10")
    for i, reducer in enumerate(("PCA", "UMAP")):
        for j, name in enumerate(SPACES):
            ax = axes[i, j]
            xy = projections[f"{name}_{reducer}"]
            for color, genre in enumerate(sorted(set(genres))):
                mask = genres == genre
                ax.scatter(*xy[mask].T, s=5, alpha=0.55, linewidths=0, color=cmap(color), label=genre)
            ax.set_title(f"{LABELS[name]} · {reducer} 2D")
            ax.set_xticks([])
            ax.set_yticks([])
    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=4, markerscale=2.2, fontsize=9)
    fig.suptitle("Held-out tracks from outer fold 0 · visual projections fitted on outer train")
    save(fig, output, "held-out-projections")
    np.savez_compressed(run / "projections.npz", track_id=track_ids, genre=genres, **projections)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=Path("output/neural-retrieval"))
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    output = args.output_dir or args.run / "figures"
    output.mkdir(parents=True, exist_ok=True)
    with threadpool_limits(limits=1):
        benchmark_plots(args.run, output)
        projection_plot(args.run, output)


if __name__ == "__main__":
    main()
