"""Error analysis on out-of-fold predictions written by `classifier.nested`.

Per model: row-normalised confusion matrix, per-genre F1, and the Instrumental metrics with
and without one artist (Blue Dot Sessions, ~21 % of Instrumental). Excluding the artist only
changes which tracks are *scored*; the models are the same nested-CV models.

    .venv-classifier/bin/python -m classifier.errors
"""
import argparse
import json
import logging
import os
from typing import Any, Dict, List, Optional

import numpy as np
from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support

from classifier.nested import OUTPUT_DIR

log = logging.getLogger("classifier")

EXCLUDED_ARTIST = "Blue Dot Sessions"
FOCUS_GENRE = "Instrumental"


def genre_metrics(y: np.ndarray, pred: np.ndarray, labels: List[str], genre: str) -> Dict[str, float]:
    p, r, f, s = precision_recall_fscore_support(y, pred, labels=[genre], zero_division=0)
    return {"precision": float(p[0]), "recall": float(r[0]), "f1": float(f[0]), "support": int(s[0]),
            "f1_macro_all_genres": float(f1_score(y, pred, labels=labels, average="macro"))}


def analyse(res: Dict[str, Any], artist: str = EXCLUDED_ARTIST, genre: str = FOCUS_GENRE) -> Dict[str, Any]:
    y, pred = np.array(res["y_true"]), np.array(res["oof_pred"])
    artists = np.array(res["artist"])
    labels = sorted(set(y))
    cm = confusion_matrix(y, pred, labels=labels)
    keep = artists != artist
    excluded = ~keep
    return {
        "labels": labels,
        "confusion_counts": cm.tolist(),
        "confusion_row_norm": (cm / cm.sum(axis=1, keepdims=True)).round(4).tolist(),
        "per_genre_f1": dict(zip(labels, f1_score(y, pred, labels=labels, average=None).round(4).tolist())),
        "f1_macro_oof": float(f1_score(y, pred, labels=labels, average="macro")),
        "focus": {
            "genre": genre, "excluded_artist": artist, "excluded_tracks": int(excluded.sum()),
            "all_tracks": genre_metrics(y, pred, labels, genre),
            "without_artist": genre_metrics(y[keep], pred[keep], labels, genre),
            # how the excluded artist's own tracks were classified
            "artist_predictions": {str(g): int(n) for g, n in zip(*np.unique(pred[excluded], return_counts=True))},
        },
    }


def main(argv: Optional[List[str]] = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--models", nargs="+", default=["logreg", "catboost"])
    p.add_argument("--output", default=os.path.join(OUTPUT_DIR, "classifier_errors.json"))
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    out: Dict[str, Any] = {}
    for model in args.models:
        path = os.path.join(OUTPUT_DIR, "classifier_%s_nested.json" % model)
        with open(path, encoding="utf-8") as fh:
            out[model] = a = analyse(json.load(fh))
        foc = a["focus"]
        print("\n== %s: OOF F1-macro %.3f" % (model, a["f1_macro_oof"]))
        print("per-genre F1: " + ", ".join("%s %.2f" % kv for kv in a["per_genre_f1"].items()))
        for k in ("all_tracks", "without_artist"):
            m = foc[k]
            print("%s %-15s P %.3f R %.3f F1 %.3f (n=%d), F1-macro %.3f" % (
                foc["genre"], k, m["precision"], m["recall"], m["f1"], m["support"], m["f1_macro_all_genres"]))
        print("%s (%d tracks) predicted as: %s" % (foc["excluded_artist"], foc["excluded_tracks"],
                                                    foc["artist_predictions"]))
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    log.info("wrote %s", args.output)


if __name__ == "__main__":
    main()
