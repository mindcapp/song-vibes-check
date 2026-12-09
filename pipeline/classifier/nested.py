"""Nested cross-validation by artist: LogReg (C) and CatBoost (depth, learning rate).

Outer loop: GroupKFold by artist (the same seeded folds as `baseline.make_cv("group_artist")`)
gives the reported score. Hyper-parameters are chosen inside each outer *training* fold only,
by a separate GroupKFold by artist over the training rows. Outer test rows are used once,
to score the model refitted on the whole training fold.

    .venv-classifier/bin/python -m classifier.nested --model logreg
    .venv-classifier/bin/python -m classifier.nested --model catboost
"""
import argparse
import itertools
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from sklearn.metrics import f1_score
from sklearn.model_selection import GridSearchCV, GroupKFold

from classifier.baseline import make_cv, make_model
from classifier.data import load_dataset
from fma_loader import SUBSETS
from preprocess import RANDOM_STATE

log = logging.getLogger("classifier")

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output")
LOGREG_CS = tuple(float(c) for c in np.logspace(-4, 1, 11))
CATBOOST_GRID = {"depth": (4, 6), "learning_rate": (0.05, 0.1)}
CATBOOST_BORDER_COUNT = 64  # fixed, not tuned: ~3x faster than the default 254 on this data
INNER_SEED = RANDOM_STATE + 1  # inner splits differ from the outer ones


@dataclass
class Tuned:
    """What a tuner returns for one outer training fold."""
    model: Any                       # fitted on the whole outer training fold
    params: Dict[str, Any]           # chosen hyper-parameters
    inner_f1: float                  # mean inner-CV F1-macro of the chosen params
    inner_groups: List[Tuple[List[str], List[str]]] = field(default_factory=list)  # (fit, val) artists
    details: Dict[str, Any] = field(default_factory=dict)


Tuner = Callable[[np.ndarray, np.ndarray, np.ndarray], Tuned]


def inner_cv(n_splits: int) -> GroupKFold:
    return GroupKFold(n_splits=n_splits, shuffle=True, random_state=INNER_SEED)


def _split_groups(cv: GroupKFold, x: np.ndarray, y: np.ndarray, groups: np.ndarray):
    return [(sorted(set(groups[a])), sorted(set(groups[b]))) for a, b in cv.split(x, y, groups)]


def tune_logreg(cs: Sequence[float] = LOGREG_CS, inner_splits: int = 5,
                n_jobs: Optional[int] = None) -> Tuner:
    def tune(x: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Tuned:
        cv = inner_cv(inner_splits)
        search = GridSearchCV(make_model(), {"logisticregression__C": list(cs)}, scoring="f1_macro",
                              cv=cv, n_jobs=n_jobs, refit=True)
        search.fit(x, y, groups=groups)
        return Tuned(model=search.best_estimator_,
                     params={"C": float(search.best_params_["logisticregression__C"])},
                     inner_f1=float(search.best_score_),
                     inner_groups=_split_groups(cv, x, y, groups))
    tune.grid = {"C": list(cs)}  # type: ignore[attr-defined]
    return tune


def make_catboost(depth: int, learning_rate: float, iterations: int, threads: int = -1) -> Any:
    from catboost import CatBoostClassifier  # optional dependency, imported lazily
    return CatBoostClassifier(loss_function="MultiClass", depth=depth, learning_rate=learning_rate,
                              iterations=iterations, border_count=CATBOOST_BORDER_COUNT,
                              random_seed=RANDOM_STATE, thread_count=threads,
                              verbose=0, allow_writing_files=False)


def tune_catboost(grid: Optional[Dict[str, Sequence[Any]]] = None, inner_splits: int = 3,
                  max_iterations: int = 3000, od_wait: int = 100, threads: int = -1) -> Tuner:
    """Per grid point: inner GroupKFold, early stopping on each inner validation fold.

    The final model is refitted on the whole outer training fold with a fixed number of
    trees = mean best iteration over the inner folds (no outer test data involved).
    """
    grid = dict(grid or CATBOOST_GRID)

    def tune(x: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Tuned:
        cv = inner_cv(inner_splits)
        splits = list(cv.split(x, y, groups))
        classes = sorted(set(y))  # all classes known even if an inner fold misses one
        best: Optional[Tuple[float, Dict[str, Any], int]] = None
        for values in itertools.product(*grid.values()):
            params = dict(zip(grid.keys(), values))
            scores, iters = [], []
            for fit_idx, val_idx in splits:
                m = make_catboost(params["depth"], params["learning_rate"], max_iterations, threads)
                m.set_params(od_type="Iter", od_wait=od_wait, use_best_model=True, class_names=classes)
                m.fit(x[fit_idx], y[fit_idx], eval_set=(x[val_idx], y[val_idx]))
                scores.append(f1_score(y[val_idx], m.predict(x[val_idx]).ravel(), average="macro"))
                iters.append(m.get_best_iteration() + 1)
            score = float(np.mean(scores))
            log.info("  catboost %s: inner F1 %.3f, best iters %s", params, score, iters)
            if best is None or score > best[0]:
                best = (score, params, int(round(np.mean(iters))))
        assert best is not None
        score, params, n_iter = best
        model = make_catboost(params["depth"], params["learning_rate"], n_iter, threads)
        model.set_params(class_names=classes)
        model.fit(x, y)
        return Tuned(model=model, params={**params, "iterations": n_iter}, inner_f1=score,
                     inner_groups=[(sorted(set(groups[a])), sorted(set(groups[b]))) for a, b in splits])
    tune.grid = {k: list(v) for k, v in grid.items()}  # type: ignore[attr-defined]
    return tune


def _predict(model: Any, x: np.ndarray) -> np.ndarray:
    return np.asarray(model.predict(x)).ravel()


def nested_cv(x: np.ndarray, y: np.ndarray, groups: np.ndarray, tuner: Tuner,
              outer: Optional[GroupKFold] = None) -> Dict[str, Any]:
    """Run the outer loop. The tuner only ever receives the outer training rows."""
    return nested_cv_many(x, y, groups, lambda _fold, x, y, groups: {
        "model": tuner(x, y, groups)
    }, outer)["model"]


def nested_cv_many(
    x: np.ndarray, y: np.ndarray, groups: np.ndarray,
    tune: Callable[[int, np.ndarray, np.ndarray, np.ndarray], Dict[str, Tuned]],
    outer: Optional[GroupKFold] = None,
) -> Dict[str, Dict[str, Any]]:
    """Evaluate models chosen in each outer train fold on a common held-out fold."""
    outer = outer or make_cv("group_artist")
    results: Dict[str, Dict[str, Any]] = {}
    seen = np.zeros(len(y), dtype=bool)
    for k, (train, test) in enumerate(outer.split(x, y, groups)):
        test_artists = set(groups[test])
        if seen[test].any() or test_artists.intersection(groups[train]):
            raise ValueError(f"outer fold {k} overlaps by artist or repeats test rows")
        seen[test] = True
        t0 = time.perf_counter()
        variants = tune(k, x[train], y[train], groups[train])
        if not variants or (k and variants.keys() != results.keys()):
            raise ValueError("the tuner must return the same models for every fold")
        for name, tuned in variants.items():
            tuning_artists = {artist for fit, val in tuned.inner_groups for artist in fit + val}
            if test_artists & tuning_artists:
                raise ValueError(f"outer fold {k} artists reached tuning for {name}")
            if k == 0:
                results[name] = {
                    "folds": [], "oof_pred": np.empty(len(y), dtype=object), "models": [],
                }
            result = results[name]
            pred_test = _predict(tuned.model, x[test])
            result["oof_pred"][test] = pred_test
            test_f1 = f1_score(y[test], pred_test, average="macro")
            train_f1 = f1_score(y[train], _predict(tuned.model, x[train]), average="macro")
            result["folds"].append({
                "fold": k, "params": tuned.params, "inner_f1_macro": tuned.inner_f1,
                "test_f1_macro": float(test_f1), "train_f1_macro": float(train_f1),
                "n_train": int(len(train)), "n_test": int(len(test)),
                "test_artists_in_train": 0, "test_artists_in_tuning": 0,
                "inner_groups": tuned.inner_groups, "test_index": test.tolist(),
                **tuned.details,
            })
            result["models"].append(tuned.model)
            log.info("fold %d %s: %s inner %.3f test %.3f train %.3f (%.1fs)", k, name,
                     tuned.params, tuned.inner_f1, test_f1, train_f1, time.perf_counter() - t0)
    if not seen.all():
        raise ValueError("outer evaluation must predict every row exactly once")
    for result in results.values():
        result["oof_pred"] = result["oof_pred"].astype(str).tolist()
    return results


def summarize(folds: List[Dict[str, Any]]) -> Dict[str, float]:
    test = np.array([f["test_f1_macro"] for f in folds])
    train = np.array([f["train_f1_macro"] for f in folds])
    return {"test_f1_macro_mean": float(test.mean()), "test_f1_macro_std": float(test.std()),
            "train_f1_macro_mean": float(train.mean()),
            "gap_train_test": float(train.mean() - test.mean())}


def feature_group_importance(models: Sequence[Any], columns: Sequence[Tuple[str, ...]]) -> Dict[str, Any]:
    """CatBoost PredictionValuesChange, averaged over outer-fold models, summed by librosa feature."""
    imp = np.mean([m.get_feature_importance() for m in models], axis=0)
    names = [c[0] for c in columns]
    out: Dict[str, Dict[str, float]] = {}
    for name in sorted(set(names)):
        mask = np.array([n == name for n in names])
        out[name] = {"total": float(imp[mask].sum()), "n_columns": int(mask.sum()),
                     "per_column": float(imp[mask].mean())}
    stat = [c[1] for c in columns]
    by_stat = {s: float(imp[np.array([t == s for t in stat])].sum()) for s in sorted(set(stat))}
    return {"by_feature": dict(sorted(out.items(), key=lambda kv: -kv[1]["total"])),
            "by_statistic": dict(sorted(by_stat.items(), key=lambda kv: -kv[1]))}


def main(argv: Optional[List[str]] = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", required=True, choices=("logreg", "catboost"))
    p.add_argument("--data-dir", default=os.path.expanduser("~/data/fma/fma_metadata"))
    p.add_argument("--subset", default="small", choices=SUBSETS)
    p.add_argument("--inner-folds", type=int, default=None, help="default: 5 logreg, 3 catboost")
    p.add_argument("--max-iterations", type=int, default=3000, help="catboost upper bound (debug: small)")
    p.add_argument("--n-jobs", type=int, default=-1)
    p.add_argument("--limit", type=int, default=None, help="first N tracks (debug)")
    p.add_argument("--output", default=None, help="default: output/classifier_<model>_nested.json")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    ds = load_dataset(args.data_dir, args.subset, args.limit)
    x = ds.x.to_numpy(dtype=np.float64)
    if args.model == "logreg":
        tuner = tune_logreg(inner_splits=args.inner_folds or 5, n_jobs=args.n_jobs)
    else:
        tuner = tune_catboost(inner_splits=args.inner_folds or 3, max_iterations=args.max_iterations,
                              threads=args.n_jobs)

    t0 = time.time()
    res = nested_cv(x, ds.y, ds.groups, tuner)
    summary = summarize(res["folds"])
    out: Dict[str, Any] = {
        "model": args.model, "subset": args.subset, "n_tracks": len(ds.y),
        "outer": {"cv": "GroupKFold(artist)", "n_splits": 5, "random_state": RANDOM_STATE},
        "inner": {"cv": "GroupKFold(artist)", "n_splits": args.inner_folds or (5 if args.model == "logreg" else 3),
                  "random_state": INNER_SEED},
        "grid": tuner.grid,
        "fixed": ({"border_count": CATBOOST_BORDER_COUNT, "max_iterations": args.max_iterations,
                   "od_wait": 100, "random_seed": RANDOM_STATE} if args.model == "catboost"
                  else {"random_state": RANDOM_STATE}),  # type: ignore[attr-defined]
        "summary": summary, "folds": res["folds"],
        "track_id": ds.x.index.tolist(), "y_true": ds.y.tolist(), "artist": ds.groups.tolist(),
        "oof_pred": res["oof_pred"], "seconds": round(time.time() - t0),
    }
    if args.model == "catboost":
        out["feature_importance"] = feature_group_importance(res["models"], list(ds.x.columns))

    for f in res["folds"]:
        f.pop("inner_groups")  # artist lists are for tests; counts above are enough on disk
    for f in res["folds"]:
        print("fold %d  %-55s inner %.3f  test %.3f  train %.3f" % (
            f["fold"], f["params"], f["inner_f1_macro"], f["test_f1_macro"], f["train_f1_macro"]))
    print("%s nested: test F1-macro %.3f ± %.3f, train %.3f, gap %.3f" % (
        args.model, summary["test_f1_macro_mean"], summary["test_f1_macro_std"],
        summary["train_f1_macro_mean"], summary["gap_train_test"]))

    path = args.output or os.path.join(OUTPUT_DIR, "classifier_%s_nested.json" % args.model)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)
    log.info("wrote %s", path)


if __name__ == "__main__":
    main()
