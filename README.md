<div align="center">

# 🎧 song-vibes-check

**Сравнение песен, поиск похожих треков и эксперименты с музыкальными эмбеддингами**

Go API объясняет сходство треков по тегам MusicBrainz. Отдельный Python-пайплайн исследует классификацию жанров и поиск соседей на FMA Small.

[![CI](https://github.com/mindcapp/song-vibes-check/actions/workflows/deploy.yml/badge.svg)](https://github.com/mindcapp/song-vibes-check/actions)
[![Python pipeline](https://github.com/mindcapp/song-vibes-check/actions/workflows/python-pipeline.yml/badge.svg)](https://github.com/mindcapp/song-vibes-check/actions/workflows/python-pipeline.yml)
![Go](https://img.shields.io/badge/Go-1.26-00ADD8?style=flat-square&logo=go&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)
![PyTorch](https://img.shields.io/badge/PyTorch-ML%20research-EE4C2C?style=flat-square&logo=pytorch&logoColor=white)

[🚀 Быстрый старт](#quick-start) · [📡 API](#api) · [🔎 Поиск треков](#track-search) · [🧪 ML-эксперименты](#ml-experiments)

[🧭 Архитектура](#architecture) · [📊 Аналитика](#analytics) · [⚙️ Настройки](#configuration) · [📈 Мониторинг](#monitoring) · [📦 Деплой](#deployment) · [⚠️ Ограничения](#limitations)

</div>

---

| Раздел | Что внутри |
|---|---|
| 🎵 [Сравнение песен](#api) | Жанровая близость по MusicBrainz, общие теги и объяснение оценки |
| 🔎 [Поиск похожих треков](#track-search) | Векторный поиск в Qdrant, фильтр по исполнителю и карта треков |
| 🧪 [Исследование на FMA Small](#ml-experiments) | Классификация жанров и сравнение PCA с эмбеддингами PyTorch MLP |
| 📊 [Аналитика прослушиваний](#analytics) | События плеера в Redpanda и ClickHouse, реранжирование по переходам |

## ✨ Возможности

- **Два счёта схожести:** классический Jaccard по множествам тегов и взвешенный — по долям голосов MusicBrainz.
- **Объяснимый ответ:** общие теги, теги только одной из песен, источник тегов и флаг `low_data`, если данных мало.
- **Нормализация тегов:** регистр, синонимы (`hip-hop` = `hip hop` = `hiphop`), стоп-лист мусорных тегов (`seen live`, годы, национальности).
- **Стабильный результат:** теги собираются из всех тегированных записей, а не из случайной страницы выдачи; счёт детерминирован.
- **Redis-кэш с деградацией:** без Redis сервис продолжает работать, просто медленнее; одинаковые параллельные запросы склеиваются (singleflight).
- **Бережное отношение к MusicBrainz:** лимит 1 запрос/с, один повтор при `503` с учётом `Retry-After`, корректный `User-Agent`.
- **Наблюдаемость:** структурные JSON-логи (`log/slog`), метрики Prometheus, готовый дашборд Grafana.

<a name="ml-experiments"></a>
<a name="ml-эксперимент-на-fma-small"></a>

## 🧪 ML-эксперименты на FMA Small

**8 000 треков · 8 жанров · 5 внешних фолдов по исполнителям**

### Поиск соседей по эмбеддингам

| Представление | SameGenre@5 | nDCG@10 |
|---|---:|---:|
| Random | 12,12% | 0,121 |
| StandardScaler 518D | 31,49% | 0,309 |
| PCA 64D | 31,31% | 0,307 |
| **PyTorch MLP 64D** | **40,77%** | **0,408** |

MLP дала **+9,46 п.п. по SameGenre@5** относительно PCA. Парный 95%-й bootstrap-интервал по исполнителям — от +8,30 до +10,63 п.п. SameGenre@5 измеряет долю треков того же жанра в топ-5. Бенчмарк проведён на ранее исследованных фолдах FMA Small. Для оценки пользовательских рекомендаций нужны отдельные данные.

<p align="center">
  <img src="pipeline/retrieval/figures/retrieval-comparison.png" width="860" alt="Сравнение SameGenre@5, MRR и nDCG@10 для Random, исходных признаков, PCA и MLP на пяти фолдах">
</p>

🔗 [Протокол и анализ ошибок](pipeline/retrieval/README.md) · [PCA/UMAP-проекции](pipeline/retrieval/figures/held-out-projections.png)

### Классификация жанров

| Модель | Accuracy | Macro-F1 |
|---|---:|---:|
| Logistic Regression | 0,519 ± 0,017 | 0,508 ± 0,014 |
| **CatBoost** | **0,545 ± 0,024** | **0,537 ± 0,022** |
| PyTorch MLP с вложенным выбором регуляризации | 0,529 ± 0,022 | 0,518 ± 0,021 |

CatBoost лидировал на всех пяти фолдах. В отчёте — сравнение трёх уровней регуляризации MLP, кривые обучения, ошибки по жанрам и команды запуска на Intel Mac.

🔗 [Эксперимент по классификации](pipeline/classifier/PYTORCH.md)

<a name="architecture"></a>

## 🧭 Как это работает

```mermaid
flowchart LR
    C[Клиент] -->|POST /compare| API[song-vibes-check]
    API --> CACHE{Redis}
    CACHE -->|hit| API
    CACHE -->|miss| SF[singleflight]
    SF --> RL[rate limiter<br/>1 req/s]
    RL --> MB[(MusicBrainz API)]
    API --> N[нормализация тегов]
    N --> S[Jaccard + weighted]
    API -->|/metrics| P[Prometheus]
    P --> G[Grafana]
```

1. Для каждой песни ищется запись в MusicBrainz и собираются теги всех её тегированных версий.
2. Если пригодных тегов меньше трёх, добавляются теги исполнителя (lookup по MBID) с весом 0,5.
3. Теги нормализуются, мусор отбрасывается.
4. Считаются `genre_score` (Jaccard) и `weighted_score` (weighted Jaccard по долям голосов внутри трека).

<a name="quick-start"></a>

## 🚀 Быстрый старт

**Требования:** Docker и Docker Compose.

```bash
git clone https://github.com/mindcapp/song-vibes-check.git
cd song-vibes-check

cp .env.example .env
echo "USER_SERVICE_SECRET_KEY=$(openssl rand -hex 32)" >> .env

docker compose up --build -d
```

| Сервис     | Адрес                          |
| ---------- | ------------------------------ |
| API        | http://127.0.0.1:8080          |
| Prometheus | http://127.0.0.1:9090          |
| Grafana    | http://127.0.0.1:3000          |

Все порты привязаны к `127.0.0.1` и наружу не публикуются.

> mood-service тяжёлый (PyTorch) и требует ключ Genius API, поэтому запускается только по запросу:
> `GENIUS_API_KEY=... docker compose --profile mood up --build`

> Поиск похожих треков нужен Qdrant, он тоже запускается по запросу — см. [Поиск похожих треков](#track-search).

**Без Docker:**

```bash
go run ./cmd/server
```

Без `REDIS_URL` сервис работает без кэша.

<a name="api"></a>

## 📡 API

| Метод | Путь       | Назначение                         |
| ----- | ---------- | ---------------------------------- |
| POST  | `/compare` | сравнение двух песен               |
| GET   | `/health`  | health check, `{"status":"ok"}`    |
| GET   | `/metrics` | метрики в формате Prometheus       |
| GET   | `/api/v1/similar` | похожие по звучанию треки (Qdrant) |
| GET   | `/api/v1/tracks/search` | поиск трека по названию или исполнителю |
| POST  | `/api/v1/events` | событие прослушивания в поток аналитики (Redpanda) |

### Пример запроса

```bash
curl -s -X POST localhost:8080/compare \
  -H 'Content-Type: application/json' \
  -d '{
    "song_a": {"artist": "Queen", "title": "Bohemian Rhapsody"},
    "song_b": {"artist": "Guns N Roses", "title": "Sweet Child O Mine"}
  }' | jq
```

### Пример ответа

```json
{
  "genre_score": 0.1698,
  "weighted_score": 0.2989,
  "shared_tags": ["rock", "hard rock", "classic rock"],
  "only_a": ["progressive rock", "art rock", "opera"],
  "only_b": ["heavy metal", "glam metal"],
  "tags_a": ["..."],
  "tags_b": ["..."],
  "tag_source_a": "recording",
  "tag_source_b": "recording",
  "low_data": false
}
```

<sub>Списки тегов сокращены для примера.</sub>

| Поле | Что значит |
| --- | --- |
| `genre_score` | Jaccard по нормализованным тегам, от 0 до 1 |
| `weighted_score` | взвешенная схожесть по долям голосов за теги |
| `shared_tags` / `only_a` / `only_b` | что совпало и что есть только у одной песни |
| `tags_a` / `tags_b` | сырые теги из MusicBrainz, без нормализации |
| `tag_source_a` / `tag_source_b` | `recording`, `mixed` (записи + исполнитель) или `artist` |
| `low_data` | `true`, если у одной из песен меньше трёх тегов — счёт ненадёжен |

### Коды ответов

| Код | Когда |
| --- | --- |
| `200` | всё хорошо |
| `400` | невалидный JSON или пустые поля |
| `404` | песня не найдена в MusicBrainz |
| `422` | песня найдена, но у неё нет тегов |
| `502` | MusicBrainz недоступен; приходит заголовок `Retry-After` |
| `500` | внутренняя ошибка (паника перехватывается и пишется в лог со стеком) |

<a name="track-search"></a>

## 🔎 Поиск похожих треков

Треки из [FMA](https://github.com/mdeff/fma) (подмножество `small`, 8 000 треков) лежат в
Qdrant: 64-мерный вектор аудиопризнаков librosa (после нормализации и PCA), косинусная
близость. Коллекцию готовит офлайн-пайплайн `pipeline/prepare_data.py` — описание
в `pipeline/README.md`. Эндпоинты включаются переменной `QDRANT_URL`; без неё они
отвечают `503`, остальной сервис работает как обычно.

### Запуск

```bash
# Qdrant из профиля vectors (порт только на 127.0.0.1) и API, знающий его адрес
QDRANT_URL=http://qdrant:6333 docker compose --profile vectors up --build -d

# один раз залить данные (с хоста, порт 6333 проброшен на loopback)
cd pipeline && .venv/bin/python prepare_data.py --qdrant-url http://127.0.0.1:6333
```

Без Docker: `QDRANT_URL=http://127.0.0.1:6333 go run ./cmd/server`.

Qdrant добавлен в корневой `docker-compose.yml` профилем `vectors`, а не вынесен
ссылкой на `pipeline/docker-compose.yml`: контейнеру `api` нужен Qdrant в той же
docker-сети (`http://qdrant:6333`), а отдельный compose создаёт свою сеть. Профиль
держит его выключенным по умолчанию, как `mood-service`. `pipeline/docker-compose.yml`
остаётся для работы с пайплайном без остального стека; одновременно оба не поднимать —
они займут один порт 6333, и данные у них в разных томах.

### `GET /api/v1/similar`

| Параметр | По умолчанию | Описание |
| --- | --- | --- |
| `track_id` | — (обязателен) | id трека FMA, положительное целое |
| `limit` | `5` | сколько соседей вернуть, от 1 до 50 |
| `exclude_same_artist` | `false` | `true` — пропустить треки того же исполнителя |
| `rerank` | `false` | `true` — переупорядочить по поведению слушателей из ClickHouse, см. [ниже](#реранжирование-по-поведению-слушателей-rerank) |

С `exclude_same_artist=true` у Qdrant берутся кандидаты с запасом (`max(6×limit, 30)`),
треки того же `artist` отбрасываются; если осталось меньше `limit`, поиск один раз
расширяется до 1000 кандидатов — так же, как метрика в `pipeline/evaluate.py`.

```bash
curl -s 'localhost:8080/api/v1/similar?track_id=38910&limit=3&exclude_same_artist=true' | jq
```

```json
{
  "track": {"track_id": 38910, "title": "greyish", "artist": "File Under Toner",
            "genre": "Experimental", "x": 11.6233, "y": -3.5402},
  "neighbors": [
    {"track_id": 9846, "title": "Computer Music/Post-Fordism", "artist": "Mattin",
     "genre": "Experimental", "x": 11.5895, "y": -3.447, "score": 0.91519415},
    {"track_id": 126516, "title": "Ancient Greece Noise", "artist": "Seiei Jack",
     "genre": "Experimental", "x": 11.6035, "y": -3.5729, "score": 0.86939424},
    {"track_id": 127350, "title": "恐怖", "artist": "Lately Kind of Yeah",
     "genre": "Electronic", "x": 11.7392, "y": -3.6218, "score": 0.865085}
  ]
}
```

Без `exclude_same_artist` первые три места заняли бы другие треки File Under Toner.
`x`, `y` — 2D-проекция UMAP для карты на фронте.

`score` — косинусная близость (1 — одинаковое направление векторов). `genre` — жанр
FMA (`genre_top`), в поиске он не участвует.

### Реранжирование по поведению слушателей (`rerank`)

Звуковая близость не знает, что слушатели на самом деле делают после трека: одного соседа
дослушивают, а другого скипают. С `rerank=true` API учитывает это, используя матрицу переходов
из ClickHouse (её собирает поток событий, см. раздел «События и аналитика»). Без `rerank`
ответ и порядок прежние, ClickHouse не запрашивается.

**Алгоритм**

1. У Qdrant берётся `max(4·limit, 20)` кандидатов (с учётом `exclude_same_artist`).
2. Одним запросом к ClickHouse достаются суммы `plays` и `skips` переходов «исходный трек →
   кандидат» (`plays` — это `complete` + `skip`, лайки не в счёт).
3. Для каждого кандидата с проигрываниями `keep_rate = 1 − skips/plays`, сглаженный к среднему:

   ```
   keeps        = plays − skips
   avg          = среднее keep_rate по кандидатам, у которых есть проигрывания (если ни у кого, 0.5)
   keep_smoothed = (keeps + k·avg) / (plays + k)            k = RERANK_SMOOTHING = 5
   score        = (1 − w)·cosine + w·keep_smoothed          w = RERANK_WEIGHT = 0.3
   ```

   У кандидата без проигрываний `keep_smoothed = avg`. Сглаживание нужно, чтобы пара, увиденная
   два раза без скипов, не обгоняла пару из 200 проигрываний с 5% скипов.
4. Кандидаты сортируются по `score` (при равенстве — по `cosine`, затем по `track_id`),
   возвращаются первые `limit`.

**Формат ответа с `rerank=true`.** У каждого соседа добавляются поля; `score` теперь итоговая
оценка, а исходная близость Qdrant вынесена в `cosine`:

| Поле | Что значит |
| --- | --- |
| `score` | `(1 − w)·cosine + w·keep_rate`, по нему отсортирован список |
| `cosine` | косинусная близость из Qdrant (в обычном ответе это поле называется `score`) |
| `keep_rate` | доля недоскипанных проигрываний после сглаживания; у пар без данных равна среднему |
| `plays` | сколько раз слушатели ставили этот трек сразу после исходного (0 — данных нет) |
| `reranked` (в корне) | `true` |

**Если реранжирование невозможно**, запрос не падает: приходит `200` с обычной выдачей Qdrant
(формат и порядок как без `rerank`, первые `limit`) и двумя полями в корне: `"reranked": false` и
`"rerank_skipped_reason"` с причиной. Так бывает, когда не задан `CLICKHOUSE_URL`, ClickHouse
недоступен, ответил ошибкой или не уложился в `CLICKHOUSE_TIMEOUT` (500 мс). Если недоступен
сам Qdrant, ответ по-прежнему `502`. Если статистика прочиталась, но пустая, это обычное
реранжирование: у всех `keep_rate = 0.5`, `plays = 0`, порядок совпадает с порядком Qdrant.

**Пример** (стенд из `lab-events/` с синтетическими событиями, сервер запущен с `CLICKHOUSE_URL`):

```bash
curl -s 'localhost:8080/api/v1/similar?track_id=49477&limit=3&rerank=true' | jq
```

```json
{
  "track": {"track_id": 49477, "title": "U Fine (Remix) (Featuring CM aka Creative)",
            "artist": "Garmisch", "genre": "Pop", "x": 6.425, "y": -1.724},
  "neighbors": [
    {"track_id": 135339, "title": "I Think From Now On", "artist": "Caleb Lemond", "genre": "Pop",
     "x": 6.382, "y": -1.778, "score": 0.753, "cosine": 0.736, "keep_rate": 0.793, "plays": 20},
    {"track_id": 105450, "title": "Favorite Addiction (Featuring Joaquin Evans)", "artist": "Deadly Combo",
     "genre": "Hip-Hop", "x": 6.249, "y": -1.911, "score": 0.706, "cosine": 0.767, "keep_rate": 0.563, "plays": 0},
    {"track_id": 147268, "title": "Keep It Up/Tranzitionz", "artist": "K.I.R.K", "genre": "Hip-Hop",
     "x": 6.248, "y": -1.942, "score": 0.657, "cosine": 0.697, "keep_rate": 0.563, "plays": 0}
  ],
  "reranked": true
}
```

<sub>Числа округлены до трёх знаков.</sub>

**Разбор.** Без `rerank` порядок такой: 105450 (cosine 0.767), 108491 (0.738), 135339 (0.736).

- **135339 поднялся с 3-го места на 1-е.** После исходного трека его ставили 20 раз и скипнули 3
  (`keeps = 17`), поэтому `keep_rate = (17 + 5·0.563)/(20 + 5) = 0.793`, а
  `score = 0.7·0.736 + 0.3·0.793 = 0.753`. Это выше, чем у 105450 с большей близостью.
- **105450 опустился на 2-е место:** данных нет (`plays: 0`), ему подставлено среднее
  `keep_rate = 0.563`, `score = 0.7·0.767 + 0.3·0.563 = 0.706`.
- **108491 (2-й у Qdrant) пропал из топ-3:** у него 29 проигрываний и 21 скип, это самый
  скипаемый переход из кандидатов, и сглаженный `keep_rate` тянет его вниз.
- `0.563` в `keep_rate` без данных — это и есть `avg` по кандидатам с проигрываниями.

> **Качество не доказано.** На синтетических событиях лаборатории реранжирование чуть снижает
> долю скипов в топ-5 и слегка повышает долю соседей того же жанра, но доверительные интервалы
> включают ноль, а сам эффект задан правилами генератора. Методика и числа — в
> [`lab-events/README.md`](lab-events/README.md). На реальном трафике его ещё нужно измерить.

### `GET /api/v1/tracks/search`

Для выпадающего списка на фронте: треки, у которых название или исполнитель содержит
`q` (без учёта регистра). Сначала совпадения в начале названия, потом в начале имени
исполнителя, потом в середине.

| Параметр | По умолчанию | Описание |
| --- | --- | --- |
| `q` | — (обязателен) | от 2 до 100 символов |
| `limit` | `10` | от 1 до 50 |

```bash
curl -s 'localhost:8080/api/v1/tracks/search?q=awol&limit=2' | jq
# {"tracks": [{"track_id": 2, "title": "Food", "artist": "AWOL", "genre": "Hip-Hop", "x": 7.6261, "y": -3.3019},
#             {"track_id": 80293, "title": "HipHop Junkfood", "artist": "AWOL", "genre": "Hip-Hop", "x": 7.9355, "y": -1.4202}]}
```

Поиск идёт по копии payload в памяти API: при первом запросе все точки читаются из
Qdrant (`scroll`) и перечитываются раз в 10 минут. Текстовый фильтр Qdrant без
полнотекстового индекса чувствителен к регистру, а 8 000 названий дешевле держать в памяти,
чем менять коллекцию.

### Коды ответов

| Код | Когда |
| --- | --- |
| `200` | всё хорошо (пустой результат — пустой массив) |
| `400` | нет `track_id`, он не положительное целое, `limit` вне диапазона, `exclude_same_artist` не булево, `q` короче 2 символов |
| `404` | трека с таким `track_id` нет в коллекции |
| `502` | Qdrant недоступен или не ответил вовремя; приходит `Retry-After` |
| `503` | поиск не настроен: не задан `QDRANT_URL` |

<a name="analytics"></a>

## 📊 События и аналитика

Плеер сообщает о каждом прослушивании, API кладёт событие в Redpanda, ClickHouse
читает топик и считает матрицу переходов «трек → следующий трек».

```
плеер ──POST /api/v1/events──▶ Go API ──franz-go, ключ session_id──▶ Redpanda
                                                         (топик vibe.events.stream)
                                                                    │
                                                ClickHouse: events_queue (Kafka engine)
                                                                    │ materialized views
                                         ┌──────────────────────────┼──────────────────┐
                                         ▼                          ▼                  ▼
                                      events                  transitions      events_per_minute
                                (сырые события)  (plays/skips/likes по паре треков)  (телеметрия)
```

Сервер сам добавляет `event_id` (UUID) и `ts_ms`. `user_id` пока анонимный
(`anon-<session_id>`); привязка к пользователю появится вместе с JWT. Отправка
асинхронная: `202` значит «принято в буфер», а не «записано в ClickHouse». Буфер
ограничен 10 000 событиями: если брокер недоступен и буфер полон, API отвечает `429`.
При остановке сервер дожидается завершения запросов и до 10 с досылает очередь.

Redpanda и ClickHouse тяжёлые, поэтому в корневой `docker-compose.yml` они не входят:
стенд живёт отдельно в [`lab-events/`](lab-events/) со своим compose. Redpanda публикует
порт `9092` на `127.0.0.1` и анонсирует адрес `localhost:9092`, поэтому к нему
подключается API, запущенный **на хосте** (`go run`). Контейнеру `api` из корневого
compose этот адрес не подходит (`localhost` внутри контейнера — сам контейнер).

```bash
# 1. стенд (Redpanda + ClickHouse)
cd lab-events && docker compose up -d && cd ..

# 2. API на хосте с включёнными событиями
REDPANDA_BROKERS=localhost:9092 go run ./cmd/server

# 3. событие
curl -s -X POST localhost:8080/api/v1/events \
  -H 'Content-Type: application/json' \
  -d '{"session_id":"web-7f3a9c21","track_id":5,"prev_track_id":2,"event_type":"skip","listen_ms":4200}'
# {"event_id":"e8d22bcb-e071-4835-9b82-5c56d2a73c8b","status":"accepted"}

# 4. через пару секунд оно в ClickHouse
docker compose -f lab-events/docker-compose.yml exec clickhouse \
  clickhouse-client -u vibe --password vibe -d vibe \
  -q "SELECT * FROM events WHERE session_id = 'web-7f3a9c21'"
```

Фронтенд (`frontend/`, страница `/similar`) шлёт эти события сам: при переходе к другому
треку — `skip` или `complete` для покинутого, по кнопке «нравится» — `like`
(подробности в [`frontend/README.md`](frontend/README.md)).

Генератор синтетической нагрузки, запросы к матрице переходов и очистка
(`docker compose down -v`) описаны в [`lab-events/README.md`](lab-events/README.md).

### `POST /api/v1/events`

| Поле | Обязательно | Ограничения |
| --- | --- | --- |
| `session_id` | да | 8–64 символа: латиница, цифры, `-`, `_` |
| `track_id` | да | положительное целое (id трека FMA) |
| `prev_track_id` | нет | положительное целое; не передаётся для первого трека сессии |
| `event_type` | да | `complete`, `skip` или `like` (лайк — отдельное событие поверх прослушивания) |
| `listen_ms` | да | от 0 до 86 400 000 |

Тело — один JSON-объект до 4 КБ; неизвестные поля отклоняются.

| Код | Когда |
| --- | --- |
| `202` | событие принято, в ответе `event_id` |
| `400` | невалидный JSON, неизвестное поле, нарушено ограничение из таблицы выше |
| `413` | тело больше 4 КБ |
| `429` | буфер отправки переполнен (брокер недоступен или не успевает); приходит `Retry-After` |
| `503` | события не настроены (`REDPANDA_BROKERS` пуст) или сервер останавливается |

<a name="configuration"></a>

## ⚙️ Конфигурация

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `MB_USER_AGENT` | `song-vibes-check/0.2.0 ( https://github.com/mindcapp/song-vibes-check )` | User-Agent для MusicBrainz, по правилам API нужен контакт |
| `REDIS_URL` | — | адрес Redis; без него кэш выключен |
| `CACHE_TTL` | `24h` | время жизни трека в кэше |
| `CACHE_LOW_DATA_TTL` | `1h` | для треков с малым числом тегов |
| `CACHE_NEGATIVE_TTL` | `10m` | для «не найдено» и «нет тегов» |
| `CACHE_ARTIST_TTL` | `72h` | для тегов исполнителя |
| `REQUEST_TIMEOUT` | `30s` | общий таймаут обработки запроса |
| `TAG_STOPLIST_FILE` | встроенный | свой стоп-лист тегов |
| `QDRANT_URL` | — | адрес Qdrant (`http://host:6333`); без него поиск похожих выключен |
| `QDRANT_COLLECTION` | `tracks` | имя коллекции |
| `QDRANT_API_KEY` | — | ключ, если в Qdrant включена аутентификация |
| `REDPANDA_BROKERS` | — | брокеры через запятую (`localhost:9092`); пусто — события выключены, `POST /api/v1/events` отвечает `503` |
| `REDPANDA_TOPIC` | `vibe.events.stream` | топик событий |
| `CLICKHOUSE_URL` | — | HTTP-адрес ClickHouse (`http://127.0.0.1:8123`); без него `rerank=true` отвечает выдачей Qdrant и `reranked: false` |
| `CLICKHOUSE_USER` | — (пользователь `default`) | пользователь, передаётся заголовком, не в URL |
| `CLICKHOUSE_PASSWORD` | — | пароль, только через окружение; у лаборатории по умолчанию `vibe`, у прода свой |
| `CLICKHOUSE_DATABASE` | `vibe` | база с таблицей `transitions` |
| `CLICKHOUSE_TIMEOUT` | `500ms` | таймаут запроса статистики; при превышении реранжирование пропускается |
| `RERANK_WEIGHT` | `0.3` | вес поведения `w`, число от 0 до 1 |
| `RERANK_SMOOTHING` | `5` | сглаживание `k` (число «средних» проигрываний), от 0 |

Некорректные `RERANK_WEIGHT` и `RERANK_SMOOTHING` не останавливают сервис: пишется предупреждение
и берётся значение по умолчанию.

Ошибки MusicBrainz в кэш не попадают.

<a name="monitoring"></a>

## 📈 Мониторинг

Дашборд Grafana подключается автоматически через provisioning.

| Метрика | Описание |
| --- | --- |
| `http_requests_total{method,path,status}` | запросы к сервису |
| `http_request_duration_seconds{method,path}` | время обработки |
| `musicbrainz_request_duration_seconds` | время запросов к MusicBrainz |
| `musicbrainz_errors_total{reason}` | ошибки MusicBrainz по причинам |
| `cache_hits_total{cache}` | попадания в кэш (`track` / `artist`) |
| `cache_misses_total{cache}` | промахи, только лидер singleflight |
| `cache_coalesced_total{cache}` | запросы, склеенные с уже идущим |
| `qdrant_request_duration_seconds{operation}` | время запросов к Qdrant (`retrieve` / `query` / `scroll`) |
| `qdrant_errors_total{operation,reason}` | ошибки Qdrant по причинам (`network`, `timeout`, `status_5xx`, …) |
| `clickhouse_request_duration_seconds` | время запроса статистики переходов в ClickHouse |
| `clickhouse_errors_total{reason}` | ошибки ClickHouse: `network`, `timeout`, `status_4xx`, `status_5xx`, `bad_response`, `canceled` |
| `similar_requests_total{mode}` | ответы `/api/v1/similar`: `plain`, `reranked`, `rerank_skipped`; доля реранжирования: `rate(…{mode="reranked"}) / sum(rate(…))` |
| `events_published_total` | события, подтверждённые брокером |
| `events_publish_errors_total{reason}` | неотправленные события: `buffer_full`, `delivery`, `closed`, `encode` |

Неизвестные пути сводятся к `other`, чтобы сканеры не раздували число рядов.

## 🧰 Тесты

```bash
go test -race ./...
```

Тесты не ходят в живой MusicBrainz: клиент проверяется на `httptest`-сервере и записанной фикстуре ответа. Для ручной проверки на живых данных есть `scripts/smoke.sh`.

<a name="deployment"></a>

## 📦 Деплой

Прод — бинарь под systemd на VPS, за nginx с TLS. GitHub Actions:

1. на каждый pull request — `gofmt`, `go vet`, `go test -race`;
2. на push в `main` — сборка, копирование бинаря на VPS, перезапуск сервиса и health-check. Если health-check не прошёл, джоба падает.

Пошаговая первичная настройка сервера (пользователь, systemd-юнит, sudoers, nginx и certbot) — в [`deploy/`](deploy/).

<a name="limitations"></a>

## ⚠️ Ограничения

- **Данные MusicBrainz краудсорсные.** Теги и голоса меняются, у малоизвестных треков их может не быть совсем.
- **Холодный запрос занимает несколько секунд** из-за лимита 1 запрос/с и возможного повтора при `503`. Повторный — миллисекунды из кэша.
- **Стабильность опирается на фильтр `tag:*`** в поиске MusicBrainz — это поведение поисковика, а не гарантия API.
- **Составные теги не пересекаются с простыми:** `british rock` и `rock` считаются разными.

## 🗺️ Roadmap

- [x] Нормализация тегов и взвешенная схожесть
- [x] Redis-кэш, singleflight, деградация без Redis
- [x] Метрики MusicBrainz и дашборд Grafana
- [ ] Проверка веток `mixed` и `artist` на живых данных
- [ ] Redis на VPS
- [ ] Связка с mood-service для сравнения по настроению текста

## 🧱 Стек

**Go 1.26** · `net/http` · `log/slog` · **Redis** (`go-redis/v9`) · **Prometheus** · **Grafana** · **Docker Compose** · **GitHub Actions** · systemd · nginx

---

<div align="center">
<sub>Сделано <a href="https://github.com/mindcapp">mindcapp</a> · данные: <a href="https://musicbrainz.org">MusicBrainz</a> (CC0)</sub>
</div>
