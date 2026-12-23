# Collab — автотесты (Python / pytest)

Автотесты на Python для проекта Collab. Все файлы тестов находятся в `autotests/`;
исходный код проекта (`backend/`, `frontend/`, `contracts/`, `chain/`, `scripts/`,
`docker-compose.yml`) не изменялся.

Краткий обзор всех сценариев по файлам — в [SCENARIOS.md](SCENARIOS.md).

## Что покрыто

| Файл | Что проверяет |
| --- | --- |
| `tests/test_unit_keccak.py` | реализация keccak256, selector, JSON-RPC hex-хелперы |
| `tests/test_unit_encoding.py` | ABI-кодирование аргументов, сборка unsigned-транзакций (`build_tx`) |
| `tests/test_unit_abi.py` | декодирование результатов `eth_call` и событий |
| `tests/test_unit_schemas.py` | Pydantic-схемы запросов и валидация |
| `tests/test_unit_misc.py` | форматирование токенов/времени/ошибок, Settings, хеширование паролей |
| `tests/test_e2e_meta.py` | `/api/health`, `/api/info`, `/api/tokens/price`, CORS, OpenAPI, 404/405 |
| `tests/test_e2e_auth.py` | регистрация, вход, ротация API-токена, дубликаты, валидация, защищённые эндпоинты |
| `tests/test_e2e_tokens.py` | покупка COLLAB за ETH через подписанные транзакции, подтверждение, события `Transfer` |
| `tests/test_e2e_tasks.py` | создание задачи (approve → createTask), балансы escrow, события, листинг/пагинация/фильтры |
| `tests/test_e2e_workflow.py` | accept, submit, revision, approve, dispute, resolve (полный/частичный/0), cancel, claim по таймауту, истёкшие дедлайны, уведомления и ошибки |
| `tests/test_e2e_indexer.py` | `/api/indexer/sync`, `/api/indexer/import-tasks`, импорт задач нерегистрированного кошелька, `/api/events`, идемпотентность |
| `tests/test_frontend_server.py` | реальный `frontend/server.js`: статика, безопасность путей, reverse-proxy `/api/*`, коды 403/404/422/502 |
| `tests/test_frontend_node.py` | существующий набор `node --test` в `frontend/` |

Маркеры:
* `integration` — E2E против живого стека (backend на `:8000`, Anvil на `:8545`, Postgres);
* `frontend` — Node-сервер и `node --test` (требуется Node.js >= 20 в `PATH`).

## Запуск стека

Обычный вариант из корня репозитория:

```powershell
docker compose up -d --build
```

### Если сборка chain-образа падает на загрузке solc

В этом окружении при сборке образа `chain` шаг `forge build` падал из-за
`403 Forbidden` при обращении к `binaries.soliditylang.org`. Обход — отдельный
Dockerfile `autotests/docker/chain.Dockerfile`, который скачивает `solc 0.8.24`
с GitHub Releases и собирает контракты с ним; подключается оверрайдом:

```powershell
docker compose -f docker-compose.yml -f autotests/docker/compose.chain.yml up -d
```

После старта проверьте здоровье:

```powershell
docker compose -f docker-compose.yml -f autotests/docker/compose.chain.yml ps
Invoke-RestMethod http://127.0.0.1:8000/api/health   # -> {"status":"ok"}
```

Порты по умолчанию: backend `127.0.0.1:8000`, Anvil `127.0.0.1:8545`,
Postgres `127.0.0.1:5432`.

## Установка окружения тестов

```powershell
python -m venv autotests\.venv
autotests\.venv\Scripts\python.exe -m pip install -r autotests\requirements.txt
```

## Запуск тестов

Из корня репозитория:

```powershell
# все тесты (unit + E2E + frontend)
$env:PYTHONUTF8='1'
autotests\.venv\Scripts\python.exe -m pytest autotests

# только unit-тесты (стек не нужен)
autotests\.venv\Scripts\python.exe -m pytest autotests -m "not integration and not frontend"

# только E2E против живого стека
autotests\.venv\Scripts\python.exe -m pytest autotests -m integration

# только frontend (Node-сервер + node --test)
autotests\.venv\Scripts\python.exe -m pytest autotests -m frontend
```

Переменные окружени:

* `COLLAB_API_URL` — адрес backend API (по умолчанию `http://127.0.0.1:8000`);
* `COLLAB_RPC_URL` — адрес Anvil JSON-RPC (по умолчанию `http://127.0.0.1:8545`).

## Устройство E2E-тестов

* Тесты работают против уже запущенного стека и не требуют чистой БД: каждый
  тест создаёт уникальных пользователей (`uuid`) и уникальные заголовки задач,
  проверяет дельты/собственные объекты, а не абсолютные счётчики.
* Свежие кошельки создаются через `eth_account.Account.create()` и получают
  тестовый ETH с аккаунта Anvil #0. Backend-транзакции подписываются локально
  как legacy-tx, отправляются в Anvil, затем подтверждаются через
  `POST /api/tasks/confirm`.
* Арбитр — аккаунт Anvil #0 (`0xf39F...2266`), зарегистрированный на backend;
  проверяется `is_arbiter == true`.
* Для проверки дедлайнов используется `evm_increaseTime` + `evm_mine` Anvil.
  Время сдвигается только вперёд и глобально, поэтому тесты создают задачи от
  текущего времени и безопасны при повторных запусках.
* `test_frontend_server.py` сам поднимает `node server.js` на свободном порту:
  один экземпляр проксирует на живой backend, второй — на закрытый порт для
  проверки 502. `test_frontend_node.py` запускает `node --test` в `frontend/`.

## Известные особенности/наблюдения (не баги тестов)

* `POST /api/tasks` возвращает `201` как для шага `approve`, так и для
  одношаговой `createTask`-транзакции.
* `BuyTokensRequest.eth_amount` не ограничивает число знаков после запятой;
  сумма меньше 1 wei проходит схему и отклоняется сервисом с `409`.
* `created_at` задачи в БД хранится с секундной точностью, сортировка списка —
  только по `created_at DESC`; в тесте пагинации сделаны паузы между
  созданиями, чтобы порядок был детерминированным.
* Декодер `TaskCreated` в backend может добавлять префикс к строковому `title`,
  поэтому тесты проверяют `title.endswith(expected)`.
* `Workflow(completed)` (решение арбитра) добавляет уведомление
  `№id · Арбитр вынес решение` и заказчику, и исполнителю; `TaskPaid` —
  `Task #id settled...` заказчику и `You were paid ...` исполнителю.
