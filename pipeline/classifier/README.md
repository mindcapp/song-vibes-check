# classifier — baseline классификации жанров

Классификатор `genre_top` по 518 признакам librosa из FMA `small` (8 000 треков, 8 жанров по 1 000).
Данные — те же, что у пайплайна (`~/data/fma/fma_metadata`, вне репозитория), загрузка через `fma_loader`.

| файл | что внутри |
|---|---|
| `eda.ipynb` | EDA: признаки и масштабы, баланс классов, исполнители и утечка, PCA 2D, итоговое сравнение |
| `data.py` | сборка датасета: признаки, жанр, исполнитель (группа для CV) |
| `baseline.py` | StandardScaler + LogisticRegression, сравнение схем CV по F1-macro |

## Запуск

```bash
cd pipeline
/usr/bin/python3 -m venv .venv-classifier      # Python 3.9, как у .venv
.venv-classifier/bin/pip install -r classifier/requirements.txt

.venv-classifier/bin/python -m classifier.baseline        # ~1 мин, пишет output/classifier_baseline.json
.venv-classifier/bin/jupyter lab classifier/eda.ipynb
.venv-classifier/bin/python -m pytest -q tests/test_classifier.py
```

Аргументы `baseline`: `--data-dir`, `--subset`, `--folds` (5), `--c` (1.0), `--n-jobs`, `--limit`, `--output`.
`--limit` перезаписывает тот же `--output`, так что для отладки задавайте отдельный файл.

## Результаты (5 фолдов, C=1.0)

| разбиение | test F1-macro | train F1-macro | тестовых треков с исполнителем из train |
|---|---|---|---|
| случайное (StratifiedKFold, shuffle) | 0.545 ± 0.006 | 0.739 | 83.2 % |
| **GroupKFold по исполнителю** | **0.470 ± 0.012** | 0.751 | 0 % |
| случайное угадывание | 0.125 | — | — |

При случайном разбиении треки одного исполнителя (часто одного альбома) попадают и в train,
и в test, и модель частично узнаёт исполнителя, а не жанр: оценка завышена на ~7.5 п.п.
Сильнее всего это видно на Instrumental (F1 0.56 → 0.42): 21 % его треков — один Blue Dot Sessions.
Официальный split FMA тоже не пересекается по исполнителям.

**Для дальнейших моделей опорная цифра — 0.470 (GroupKFold по исполнителю).**

Группа — `artist.name`, как в `evaluate.py` (в `small` 3 имени имеют несколько `artist.id`;
объединять их строже).
