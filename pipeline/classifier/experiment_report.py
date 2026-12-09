"""Compare aligned nested-CV out-of-fold predictions and plot experiment diagnostics."""
import argparse
import json
from pathlib import Path
from typing import Dict, List

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from sklearn.metrics import accuracy_score, f1_score, precision_recall_fscore_support

from classifier.errors import analyse
from classifier.nested import OUTPUT_DIR

LABELS = {
    "logreg": "Logistic Regression", "catboost": "CatBoost",
    "mlp-weak": "MLP weak", "mlp-moderate": "MLP moderate",
    "mlp-strong": "MLP strong", "mlp-selected": "MLP nested selection",
}
PRF = ("precision", "recall", "f1")


def display_name(name: str) -> str:
    return LABELS.get(name, name)


def check_alignment(reference: dict, result: dict) -> None:
    for key in ("track_id", "y_true", "artist", "outer", "subset"):
        if result[key] != reference[key]:
            raise ValueError(f"{result['model']}: mismatched {key}")
    folds = result["folds"]
    if [(f["fold"], f["test_index"]) for f in folds] != [
        (f["fold"], f["test_index"]) for f in reference["folds"]
    ]:
        raise ValueError(f"{result['model']}: outer fold mismatch")
    track_ids = result["track_id"]
    n = len(track_ids)
    seen = [i for fold in folds for i in fold["test_index"]]
    if sorted(seen) != list(range(n)) or len(set(track_ids)) != n:
        raise ValueError(f"{result['model']}: outer evaluation must cover each unique track once")
    artist_fold = {}
    for fold in folds:
        if fold["test_artists_in_train"] or fold["test_artists_in_tuning"]:
            raise ValueError(f"{result['model']}: recorded artist leakage")
        for i in fold["test_index"]:
            artist = result["artist"][i]
            if artist_fold.setdefault(artist, fold["fold"]) != fold["fold"]:
                raise ValueError(f"{result['model']}: artist in more than one test fold")
    if len(result["oof_pred"]) != n or set(result["oof_pred"]) - set(result["y_true"]):
        raise ValueError(f"{result['model']}: invalid out-of-fold predictions")


def metrics(y: np.ndarray, pred: np.ndarray, labels: List[str]) -> dict:
    precision, recall, f1, support = precision_recall_fscore_support(
        y, pred, labels=labels, zero_division=0,
    )
    per_genre = {
        label: {"precision": float(p), "recall": float(r), "f1": float(f), "support": int(s)}
        for label, p, r, f, s in zip(labels, precision, recall, f1, support)
    }
    return {"accuracy": float(accuracy_score(y, pred)), "f1_macro": float(f1.mean()),
            "per_genre": per_genre}


def mean_std(values: List[float]) -> Dict[str, float]:
    return {"mean": float(np.mean(values)), "std": float(np.std(values))}


def summarize_model(result: dict) -> dict:
    y, pred = np.asarray(result["y_true"]), np.asarray(result["oof_pred"])
    labels = sorted(set(y))
    folds = []
    for fold in result["folds"]:
        idx = fold["test_index"]
        row = metrics(y[idx], pred[idx], labels)
        expected = f1_score(y[idx], pred[idx], average="macro")
        if not np.isclose(expected, fold["test_f1_macro"], atol=1e-12, rtol=0):
            raise ValueError(f"{result['model']}: OOF F1 disagrees with fold {fold['fold']}")
        folds.append({
            **row, "fold": fold["fold"], "params": fold["params"],
            "train_f1_macro": fold["train_f1_macro"], "inner_f1_macro": fold["inner_f1_macro"],
            "gap": fold["train_f1_macro"] - row["f1_macro"],
        })
    fold_summary = {
        key: mean_std([fold[key] for fold in folds])
        for key in ("accuracy", "f1_macro", "train_f1_macro", "gap")
    }
    per_genre = {
        genre: {
            key: mean_std([fold["per_genre"][genre][key] for fold in folds])
            for key in PRF
        }
        for genre in labels
    }
    errors = analyse(result)
    matrix = errors["confusion_counts"]
    confusions = [
        {"true": truth, "predicted": guess, "count": matrix[i][j]}
        for i, truth in enumerate(labels) for j, guess in enumerate(labels) if i != j
    ]
    confusions.sort(key=lambda pair: pair["count"], reverse=True)
    return {
        "folds": folds, "fold_summary": fold_summary, "fold_per_genre": per_genre,
        "oof": metrics(y, pred, labels), "errors": errors,
        "largest_confusions": confusions[:5], "seconds": result["seconds"],
    }


def save_plot(fig: plt.Figure, output: Path, name: str) -> None:
    fig.savefig(output / f"{name}.png", dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def performance_plot(models: dict, output: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(11, 4), layout="constrained")
    names = [display_name(name) for name in models]
    for ax, metric, title in zip(axes, ("accuracy", "f1_macro"), ("Accuracy", "Macro-F1")):
        stats = [model["fold_summary"][metric] for model in models.values()]
        ax.errorbar([v["mean"] for v in stats], names, xerr=[v["std"] for v in stats],
                    fmt="o", capsize=4, color="#154f77")
        for pos, model in enumerate(models.values()):
            ax.scatter([f[metric] for f in model["folds"]], [pos] * len(model["folds"]),
                       color="#557185", s=10, alpha=0.45)
        ax.invert_yaxis()
        ax.set_title(title)
        ax.set_xlabel("Outer test score")
        ax.grid(axis="x", alpha=0.25)
    fig.suptitle("Artist-grouped outer CV · mean ± SD and individual folds")
    save_plot(fig, output, "comparison")


def genre_plot(models: dict, labels: List[str], output: Path) -> None:
    fig, axes = plt.subplots(2, 4, figsize=(13, 6), sharex=True, sharey=True, layout="constrained")
    names = [display_name(name) for name in models]
    for ax, genre in zip(axes.flat, labels):
        for pos, model in enumerate(models.values()):
            values = [f["per_genre"][genre]["f1"] for f in model["folds"]]
            ax.scatter(values, [pos] * len(values), color="#557185", s=16, alpha=0.55)
            ax.scatter(model["oof"]["per_genre"][genre]["f1"], pos, color="#b23535", marker="D", s=26)
        ax.set_yticks(range(len(names)), labels=names, fontsize=8)
        ax.set_title(genre)
        ax.grid(axis="x", alpha=0.25)
        ax.set_xlim(0, 1)
    axes[0, 0].invert_yaxis()
    fig.supxlabel("F1 · dots show outer folds · diamonds show pooled OOF")
    save_plot(fig, output, "genres")


def confusion_plot(models: dict, labels: List[str], output: Path) -> None:
    ncols = min(len(models), 3)
    nrows = (len(models) + ncols - 1) // ncols
    fig, axes = plt.subplots(nrows, ncols, figsize=(4.5 * ncols, 4.1 * nrows),
                             squeeze=False, layout="constrained")
    for ax, (name, model) in zip(axes.flat, models.items()):
        matrix = np.asarray(model["errors"]["confusion_row_norm"])
        im = ax.imshow(matrix, vmin=0, vmax=1, cmap="Blues")
        ax.set_title(display_name(name))
        ax.set_xticks(range(len(labels)), labels, rotation=45, ha="right", fontsize=8)
        ax.set_yticks(range(len(labels)), labels, fontsize=8)
        for i, j in np.ndindex(matrix.shape):
            ax.text(j, i, f"{matrix[i, j]:.0%}", ha="center", va="center", fontsize=7,
                    color="white" if matrix[i, j] > 0.5 else "#222222")
    for ax in list(axes.flat)[len(models):]:
        ax.set_visible(False)
    fig.colorbar(im, ax=list(axes.flat), shrink=0.75)
    fig.supxlabel("Predicted genre")
    fig.supylabel("True genre")
    fig.suptitle("Out-of-fold confusion · normalized by true genre")
    save_plot(fig, output, "confusion")


def learning_plot(results: Dict[str, dict], output: Path) -> None:
    profiles = [
        (name, data) for name, data in results.items()
        if name != "mlp-selected" and "inner_training" in data["folds"][0]
    ]
    if not profiles:
        return
    fig, axes = plt.subplots(len(profiles), 2, figsize=(11, 2.6 * len(profiles)),
                             squeeze=False, layout="constrained")
    for (name, result), row in zip(profiles, axes):
        scores = [run for fold in result["folds"] for run in fold["inner_training"]]
        for ax, metric, label in zip(row, ("loss", "f1_macro"), ("Cross-entropy", "Macro-F1")):
            for i, run in enumerate(scores):
                history = run["history"]
                epochs = [point["epoch"] for point in history]
                for split, color, legend in (("train", "#154f77", "Train"), ("val", "#b23535", "Validation")):
                    ax.plot(epochs, [point[f"{split}_{metric}"] for point in history], color=color,
                            alpha=0.20, label=legend if i == 0 else None)
                best_epoch = run["best_epoch"]
                ax.scatter(best_epoch, history[best_epoch - 1][f"val_{metric}"], marker="+",
                           s=24, color="#8f2424", label="Best validation F1" if i == 0 else None)
            ax.set_title(f"{display_name(name)} · {label}")
            ax.set_xlabel("Epoch")
            ax.grid(alpha=0.2)
            ax.legend(loc="best", fontsize=8)
    fig.suptitle("Learning curves · one line per inner split and outer training fold")
    save_plot(fig, output, "learning-curves")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=Path(OUTPUT_DIR) / "pytorch-genre")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--models", nargs="+", default=list(LABELS))
    args = parser.parse_args()
    output = args.output_dir or args.input_dir / "report"
    results = {name: json.loads((args.input_dir / f"{name}.json").read_text()) for name in args.models}
    reference = next(iter(results.values()))
    models = {}
    for name, result in results.items():
        check_alignment(reference, result)
        models[name] = summarize_model(result)
    output.mkdir(parents=True, exist_ok=True)
    labels = sorted(set(reference["y_true"]))
    performance_plot(models, output)
    genre_plot(models, labels, output)
    confusion_plot(models, labels, output)
    learning_plot(results, output)
    (output / "metrics.json").write_text(json.dumps(models, ensure_ascii=False, indent=2) + "\n")
    for name, model in models.items():
        scores = model["fold_summary"]
        acc, f1 = scores["accuracy"], scores["f1_macro"]
        print(f"{name:14} Acc {acc['mean']:.3f} ± {acc['std']:.3f}  "
              f"F1 {f1['mean']:.3f} ± {f1['std']:.3f}  {model['seconds']:.1f}s")


if __name__ == "__main__":
    main()
