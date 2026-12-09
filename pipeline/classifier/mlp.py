"""CPU genre MLP and checkpoint inference over ordered raw audio features."""
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence, Tuple

import numpy as np
import torch
from sklearn.preprocessing import StandardScaler
from torch import nn


class GenreMLP(nn.Module):
    def __init__(
        self, input_size: int, n_classes: int, hidden_sizes: Sequence[int] = (256, 128),
        embedding_size: int = 64, dropout: float = 0.25,
    ) -> None:
        super().__init__()
        self.input_size = input_size
        self.embedding_size = embedding_size
        self.hidden_sizes = tuple(hidden_sizes)
        self.dropout = dropout
        self.n_classes = n_classes
        layers = []
        previous = input_size
        for size in hidden_sizes:
            layers.extend((nn.Linear(previous, size), nn.ReLU(), nn.Dropout(dropout)))
            previous = size
        self.encoder = nn.Sequential(*layers, nn.Linear(previous, embedding_size), nn.ReLU())
        self.classifier = nn.Sequential(nn.Dropout(dropout), nn.Linear(embedding_size, n_classes))

    def embed(self, features: torch.Tensor) -> torch.Tensor:
        if features.ndim != 2 or features.shape[1] != self.input_size:
            raise ValueError(f"expected a [batch, {self.input_size}] feature tensor")
        return self.encoder(features)

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        return self.classifier(self.embed(features))


@dataclass(frozen=True)
class FeatureScaler:
    mean: np.ndarray
    scale: np.ndarray

    @classmethod
    def fit(cls, train: np.ndarray) -> "FeatureScaler":
        scaler = StandardScaler().fit(train)
        return cls(scaler.mean_, scaler.scale_)

    def transform(self, features: np.ndarray) -> torch.Tensor:
        if features.ndim != 2 or features.shape[1] != len(self.mean):
            raise ValueError(f"expected an array with {len(self.mean)} feature columns")
        scaled = ((features - self.mean) / self.scale).astype(np.float32)
        if not np.isfinite(scaled).all():
            raise ValueError("scaled features must be finite")
        return torch.from_numpy(scaled)


@dataclass
class FittedMLP:
    model: GenreMLP
    scaler: FeatureScaler
    classes: Tuple[str, ...]

    @torch.inference_mode()
    def predict(self, features: np.ndarray) -> np.ndarray:
        self.model.eval()
        indices = self.model(self.scaler.transform(features)).argmax(dim=1).numpy()
        return np.asarray(self.classes)[indices]

    @torch.inference_mode()
    def embed(self, features: np.ndarray) -> np.ndarray:
        self.model.eval()
        return self.model.embed(self.scaler.transform(features)).numpy()


def save_checkpoint(
    path: Path, fitted: FittedMLP, columns: Sequence[Sequence[str]], epoch: int,
) -> None:
    model = fitted.model
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "version": 1,
        "epoch": epoch,
        "architecture": {
            "input_size": model.input_size, "n_classes": model.n_classes,
            "hidden_sizes": list(model.hidden_sizes), "embedding_size": model.embedding_size,
            "dropout": model.dropout,
        },
        "classes": list(fitted.classes),
        "columns": [list(column) for column in columns],
        "mean": torch.from_numpy(fitted.scaler.mean),
        "scale": torch.from_numpy(fitted.scaler.scale),
        "state_dict": model.state_dict(),
    }, path)


def load_checkpoint(path: Path) -> Tuple[FittedMLP, Tuple[Tuple[str, ...], ...]]:
    """Load inference on CPU. Supply raw features in the returned column order."""
    checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    if checkpoint["version"] != 1:
        raise ValueError("unsupported MLP checkpoint version")
    model = GenreMLP(**checkpoint["architecture"])
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    scaler = FeatureScaler(checkpoint["mean"].numpy(), checkpoint["scale"].numpy())
    fitted = FittedMLP(model, scaler, tuple(checkpoint["classes"]))
    return fitted, tuple(tuple(column) for column in checkpoint["columns"])
