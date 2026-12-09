"""Baseline genre classifier: StandardScaler + LogisticRegression on librosa features.

Compares two cross-validation schemes by F1-macro:
  random       StratifiedKFold with shuffle: tracks of one artist land in train and test
  group_artist GroupKFold by artist: every artist is entirely in train or in test

    .venv-classifier/bin/python -m classifier.baseline
"""
import argparse
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.model_selection import GroupKFold, StratifiedKFold, cross_val_predict, cross_validate
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import StandardScaler

from classifier.data import load_dataset
from fma_loader import SUBSETS
from preprocess import RANDOM_STATE

log = logging.getLogger("classifier")

SCHEMES = ("random", "group_artist")


def make_model(c: float = 1.0, max_iter: int = 3000) -> Pipeline:
    # scaler inside the pipeline => fitted on the train fold only
    return make_pipeline(
        StandardScaler(),
        LogisticRegression(C=c, max_iter=max_iter, random_state=RANDOM_STATE),
    )


def make_cv(scheme: str, n_splits: int = 5, seed: int = RANDOM_STATE) -> Any:
    if scheme == "random":
        return StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
    if scheme == "group_artist":
        return GroupKFold(n_splits=n_splits, shuffle=True, random_state=seed)
    raise ValueError("unknown scheme %r, expected one of %s" % (scheme, SCHEMES))


def artist_overlap(cv: Any, x: Any, y: np.ndarray, groups: np.ndarray) -> List[float]:
    """Per fold: share of test tracks whose artist also has tracks in train."""
    shares = []
    split_groups = groups if isinstance(cv, GroupKFold) else None
    for train, test in cv.split(x, y, split_groups):
        seen = set(groups[train])
        shares.append(float(np.mean([g in seen for g in groups[test]])))
    return shares


def evaluate_scheme(
    model: Pipeline, x: np.ndarray, y: np.ndarray, groups: np.ndarray,
    scheme: str, n_splits: int = 5, n_jobs: Optional[int] = None,
) -> Dict[str, Any]:
    cv = make_cv(scheme, n_splits)
    cv_groups = groups if scheme == "group_artist" else None  # StratifiedKFold ignores them
    res = cross_validate(model, x, y, groups=cv_groups, cv=cv, scoring="f1_macro",
                         return_train_score=True, n_jobs=n_jobs)
    # same folds (cv is seeded), out-of-fold predictions for per-genre F1
    pred = cross_val_predict(model, x, y, groups=cv_groups, cv=cv, n_jobs=n_jobs)
    labels = sorted(set(y))
    return {
        "scheme": scheme,
        "test_f1_macro": res["test_score"].tolist(),
        "train_f1_macro": res["train_score"].tolist(),
        "artist_overlap": artist_overlap(cv, x, y, groups),
        "per_genre_f1": dict(zip(labels, f1_score(y, pred, labels=labels, average=None).round(4).tolist())),
    }


def summary_table(results: List[Dict[str, Any]]) -> str:
    lines = [
        "| split | test F1-macro | train F1-macro | test tracks with artist seen in train |",
        "|---|---|---|---|",
    ]
    for r in results:
        t, tr = np.array(r["test_f1_macro"]), np.array(r["train_f1_macro"])
        lines.append("| %s | %.3f ± %.3f | %.3f | %.1f %% |" % (
            r["scheme"], t.mean(), t.std(), tr.mean(), 100 * np.mean(r["artist_overlap"])))
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", default=os.path.expanduser("~/data/fma/fma_metadata"))
    p.add_argument("--subset", default="small", choices=SUBSETS)
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--c", type=float, default=1.0, help="LogisticRegression C")
    p.add_argument("--n-jobs", type=int, default=-1)
    p.add_argument("--limit", type=int, default=None, help="first N tracks (debug)")
    p.add_argument("--output", default=os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output", "classifier_baseline.json"))
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    ds = load_dataset(args.data_dir, args.subset, args.limit)
    x = ds.x.to_numpy(dtype=np.float64)
    model = make_model(args.c)

    results = []
    for scheme in SCHEMES:
        t0 = time.time()
        r = evaluate_scheme(model, x, ds.y, ds.groups, scheme, args.folds, args.n_jobs)
        log.info("%s: F1-macro %.3f (%.0fs)", scheme, np.mean(r["test_f1_macro"]), time.time() - t0)
        results.append(r)

    print("\n" + summary_table(results))
    print("\nrandom guess F1-macro ~ %.3f (%d balanced classes)" % (1 / len(set(ds.y)), len(set(ds.y))))

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump({"subset": args.subset, "n_tracks": len(ds.y), "folds": args.folds,
                   "C": args.c, "results": results}, fh, indent=2, ensure_ascii=False)
    log.info("wrote %s", args.output)


if __name__ == "__main__":
    main()
