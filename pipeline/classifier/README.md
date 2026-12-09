# classifier — классификация жанров

Классификатор `genre_top` по 518 признакам librosa из FMA `small` (8 000 треков, 8 жанров по 1 000).
Данные — те же, что у пайплайна (`~/data/fma/fma_metadata`, вне репозитория), загрузка через `fma_loader`.

| файл | что внутри |
|---|---|
| `eda.ipynb` | EDA: признаки и масштабы, баланс классов, исполнители и утечка, PCA 2D, итоговое сравнение |
| `data.py` | сборка датасета: признаки, жанр, исполнитель (группа для CV) |
| `baseline.py` | StandardScaler + LogisticRegression, сравнение схем CV по F1-macro |
| `nested.py` | вложенная CV по исполнителю: LogReg (подбор `C`) и CatBoost (подбор depth / learning rate) |
| `errors.py` | разбор ошибок по out-of-fold предсказаниям: confusion matrix, F1 по жанрам, Instrumental без Blue Dot Sessions |

Эксперимент с MLP, сравнение на общих outer folds и инструкции запуска на Intel Mac описаны в [PyTorch-эксперименте](PYTORCH.md).

## Запуск

```bash
cd pipeline
/usr/bin/python3 -m venv .venv-classifier      # Python 3.9, как у .venv
.venv-classifier/bin/pip install -r classifier/requirements.txt

.venv-classifier/bin/python -m classifier.baseline        # ~1 мин, пишет output/classifier_baseline.json
.venv-classifier/bin/python -m classifier.nested --model logreg    # ~4 мин, output/classifier_logreg_nested.json
.venv-classifier/bin/python -m classifier.nested --model catboost  # ~45 мин (8 ядер), output/classifier_catboost_nested.json
.venv-classifier/bin/python -m classifier.errors                   # output/classifier_errors.json
.venv-classifier/bin/jupyter lab classifier/eda.ipynb              # читает все json, числа не вписаны руками
.venv-classifier/bin/python -m pytest -q tests/test_classifier.py tests/test_nested.py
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

**Для дальнейших моделей метрика — F1-macro на GroupKFold по исполнителю.** Baseline при C=1 — 0.470;
после подбора гиперпараметров во вложенной CV — 0.508 (LogReg) и 0.537 (CatBoost), см. ниже.

Группа — `artist.name`, как в `evaluate.py` (в `small` 3 имени имеют несколько `artist.id`;
объединять их строже).

## Вложенная валидация (`nested.py`)

Внешний цикл — `GroupKFold` по исполнителю, 5 фолдов, те же фолды, что у baseline (seed 42).
Гиперпараметры подбираются только внутри обучающего фолда отдельным `GroupKFold` по исполнителю
(seed 43); внешний тестовый фолд используется один раз — для оценки модели, переобученной на всём
обучающем фолде. Тесты (`tests/test_nested.py`) проверяют, что строки и исполнители тестового фолда
не попадают в подбор, и что внешние и внутренние фолды не пересекаются по исполнителям.

- **LogReg**: сетка `C` = 1e-4 … 1e1, 11 точек по логарифмической шкале, внутри 5 фолдов.
- **CatBoost**: сетка depth {4, 6} × learning_rate {0.05, 0.1}, внутри 3 фолда. Ранняя остановка
  (od_wait 100, до 3000 деревьев) по внутреннему валидационному фолду; финальная модель обучается
  на всём обучающем фолде с числом деревьев = среднее лучших итераций по внутренним фолдам.
  `random_seed=42`, `border_count=64` (зафиксирован ради скорости, не подбирался).

## Результаты

F1-macro, 5 внешних фолдов, `small` (8 000 треков, 8 жанров). Разрыв = train − test.

| модель | разбиение | test F1-macro | train F1-macro | разрыв |
|---|---|---|---|---|
| LogReg, C=1 | случайное (StratifiedKFold) | 0.545 ± 0.006 | 0.739 | 0.194 |
| LogReg, C=1 | GroupKFold по исполнителю | 0.470 ± 0.012 | 0.751 | 0.281 |
| LogReg, C подобран (0.01 во всех фолдах) | вложенная, GroupKFold по исполнителю | 0.508 ± 0.014 | 0.674 | 0.166 |
| **CatBoost**, depth/lr подобраны | вложенная, GroupKFold по исполнителю | **0.537 ± 0.022** | 0.892 | 0.355 |
| случайное угадывание | — | 0.125 | — | — |

- Подбор `C` дал +0.038 к опорным 0.470: при C=1 модель недорегуляризована.
- CatBoost лучше подобранного LogReg на всех 5 тех же фолдах, на +0.022 … +0.043 (в среднем +0.028),
  но переобучается сильнее (train 0.89). Выбран depth 4 и lr 0.05 в 4 фолдах из 5 (в одном — depth 6):
  обе величины на краю сетки, меньшие значения не проверялись.
- F1 по жанрам (CatBoost): лучше всех Hip-Hop и Rock (0.63), хуже всех Pop (0.31) — он равномерно
  размазан по остальным жанрам. Experimental и Instrumental путаются друг с другом.
- Instrumental: F1 0.509 на всех треках и 0.481 без Blue Dot Sessions (208 треков); у LogReg 0.469 → 0.438.
  Исключение одного исполнителя ухудшает precision: убираются его верно распознанные треки, а ложные
  Instrumental из других жанров остаются. Сами треки BDS модели распознают примерно наполовину
  (~50 % — Instrumental, остальные — Experimental и Folk).
- Важность признаков CatBoost по типам: mfcc 42 %, spectral_contrast 19 %, tonnetz 8 %, chroma_* по 5–7 %;
  в пересчёте на колонку выше всего rmse и spectral_contrast.

Цифры генерируются в `output/classifier_*.json` (`output/` не в git); ноутбук читает их оттуда.
