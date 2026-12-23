# Сценарии автотестов Collab

Краткий обзор всех 249 проверок из `autotests/tests/`. Команды запуска и настройка окружения — в [README.md](README.md).

Обозначения: **unit** — без запущенного стека, **E2E** — против живого backend/Anvil/Postgres, **frontend** — Node-сервер и `node --test`.

---

## Unit-тесты (94 проверки)

### `test_unit_keccak.py` — 5 проверок
Чистая Python-реализация keccak-256.

- Известные векторы keccak256: пустая строка, `abc`, строка длиннее одного блока (`a * 200`).
- Результат keccak256 — ровно 32 байта.
- Селекторы функций (`transfer`, `approve`, `balanceOf`, `buy`, `acceptTask`, `createTask`, `submitWork`, `resolveDispute`) совпадают с эталонными.
- Топики событий (`Transfer`, `TaskCreated`, `Workflow`, `TaskPaid`, `TimeoutClaimed`) совпадают с эталонными сигнатурами.
- Формат селектора (`0x` + 8 hex) и топика события (`0x` + 64 hex).

### `test_unit_encoding.py` — 15 проверок
Кодирование аргументов и сборка unsigned-транзакций.

- `encode_address` (нижний регистр, дополнение нулями) и `decode_address`.
- `encode_uint256`: границы 0, 1, `2**256-1`, ошибки на `-1` и `2**256`.
- `encode_bytes32`: короткое и длинное значение (усечение до 32 байт).
- Разбор сигнатуры функции (`_split_signature`), сборка `FunctionCall.data` и `.method`.
- `encode_string_args`: пустой список, несколько строк (включая Unicode/эмодзи и пустую строку), обратное декодирование через `eth_abi`.
- `encode_create_task` декодируется в исходные `(amount, period, title, description)`.
- `encode_note` без выплаты и с выплатой (сумма арбитра).
- Компактный JSON в `dumps`.
- `UnsignedTx.to_dict()` — полный набор и строковые числовые поля.
- `build_tx`: сборка транзакции из `FunctionCall`, `eth_call`-симуляция, nonce/chainId/gas (`estimate * 1.2`), gasPrice, `signatureMessage`.
- `build_tx`: ошибка симуляции оборачивается в `ChainError` со статусом 502.
- `build_tx`: округление газа вниз при дробном результате.
- `EthClient.call_uint256`: формирование JSON-RPC `eth_call` с селектором и аргументами.

### `test_unit_abi.py` — 21 проверка
Декодирование ответов `eth_call` и логов контрактов.

- `decode_eth_call`: распакованный tuple, обёрнутый tuple, ответ без префикса `0x`.
- Статусы задач: маппинг числовых значений в имена, неизвестный статус → `None`.
- Пустые строки в ответах `eth_call`.
- Некорректные payload'ы отклоняются.
- Декодирование событий: `TaskAccepted`, `Workflow` (с Unicode-заметкой), `TaskPaid`, `TaskCancelled`, `TimeoutClaimed`, `Transfer`, статические поля `TaskCreated`.
- Неизвестный или пустой topic игнорируется.

### `test_unit_misc.py` — 14 проверок
Мелкие утилиты и настройки.

- `fmt_tokens`: форматирование с 18 и меньшим числом decimals, обрезание нулей.
- `ts`: преобразование unix-времени.
- Классы ошибок: HTTP-статусы (`409`, `403`, `404`, `502`), сохранение сообщения.
- Dataclass `Notice`.
- `Settings`: адреса приводятся к нижнему регистру, значения по умолчанию.
- `Settings.contracts_configured`: требуется ненулевой token и escrow.
- `hash_password`: детерминированный salted SHA-256.

### `test_unit_schemas.py` — 39 проверок
Pydantic-схемы запросов.

- `RegisterRequest`: нормализация wallet, невалидные адреса, лимиты длины username/password.
- `LoginRequest`: принимает любые короткие/длинные креды (валидация длины не требуется).
- `ConfirmRequest`: нормализация tx-хеша, отклонение невалидных хешей.
- `TaskCreateRequest`: значения по умолчанию, числовой `amount`, лимиты title/description, отклонение нулевых/отрицательных/слишком дробных сумм, границы `delivery_period_days` (1..365).
- `ApproveRequest`: необязательная положительная `pay_amount`.
- `BuyTokensRequest`: только положительная `eth_amount`.
- `WorkflowRequest`: тримминг `note`, допустимость `pay_amount=0`, отклонение пустых/слишком длинных заметок и NUL-байтов, границы и валидация выплаты.

---

## E2E-тесты API (109 проверок)

### `test_e2e_meta.py` — 8 проверок
- `GET /api/health` → `200 {"status":"ok"}`.
- `GET /api/info`: доступность цепи, `chain_id`/`node_chain_id == 31337`, код контрактов token и escrow реально задеплоен в Anvil, `token_decimals == 18`.
- `GET /api/tokens/price`: цена в wei и ETH (`0.0001`) согласована с контрактом.
- CORS: `Access-Control-Allow-Origin: *`, preflight `OPTIONS` с `X-API-Token, Content-Type`.
- `GET /openapi.json`: документированы все публичные маршруты.
- Неизвестный маршрут → `404`, неверный метод → `405`.
- `GET /api/tasks/{id}`: несуществующая задача → `404`, нечисловой id → `422`.
- Маршрут `/api/tasks/confirm` не перехватывается `/api/tasks/{task_id}`.

### `test_e2e_auth.py` — 52 проверки
- Полный flow: регистрация → `GET /api/users/me` → неверный/несуществующий логин (`403`) → успешный логин → ротация токена (старый токен `403`, новый работает).
- Нормализация wallet при регистрации (trim, `0X`, верхний регистр → нижний).
- Конфликты: занятый username, занятый wallet (включая верхний регистр и `0X`) → `409`.
- Валидация регистрации: отсутствующие поля, длины username/password, форматы wallet, пробельный username → `422`.
- Отсутствие/невалидный JSON в теле запроса → `422`.
- Логин с произвольными короткими кредами → `403 invalid credentials` (не `422`).
- Все защищённые эндпоинты без токена / с пустым / неверным токеном → `403 invalid or missing API token` (12 эндпоинтов × 3 варианта).
- `X-API-Token` в нижнем регистре заголовка принимается.

### `test_e2e_tokens.py` — 16 проверок
- Покупка `0.1 ETH` → `1000 COLLAB`: ответ содержит `requires_signature`, транзакцию на token с `value=1e17`, `data='0xa6f2ae3a'`, `tokens_to_receive='1000'`, `current_balance='0'`.
- После локальной подписи, отправки в Anvil и `POST /api/tasks/confirm` (с нормализацией хеша `0X`/верхний регистр и повторным confirm): баланс `1000`, `balance_raw`, уменьшение ETH-баланса на сумму + газ, событие `Transfer` от нулевого адреса с `task_id=None`.
- Повторные покупки (`0.01` → 100, `0.05` → 500): корректный `current_balance` и накопительный баланс.
- Валидация `eth_amount` (нет поля, `0`, отрицательное, `abc`, `null`) → `422`; отсутствие тела → `422`.
- Сумма меньше 1 wei проходит схему, но отклоняется сервисом → `409`.
- Покупка без ETH: симуляция ревертится → `502`, баланс не меняется.
- Валидация `POST /api/tasks/confirm`: пустой/короткий/длинный хеш без `0x` → `422`.
- «Сырая» покупка напрямую через Anvil без payload от backend, затем confirm и начисление баланса.

### `test_e2e_tasks.py` — 19 проверок
- Создание задачи в два шага: первый `POST` → `201` со `steps=[approve, create]` и пустым create; approve-транзакция на token с `approve(escrow, amount)`, после неё allowance равен сумме, задача ещё не создана.
- Второй `POST` → `201` с одной `createTask`-транзакцией; после отправки задача проиндексирована: все поля (`amount`, `amount_raw`, `amount_formatted`, статус `open`, хеши, даты), история пуста, `paid/refund` отсутствуют.
- Балансы: customer `900`, escrow `+100`, allowance `0`; `on_chain`-поля (customer, freelancer=zero, amount, balance, deadline=0, deliveryPeriod, title/description, форматированные суммы).
- Событие `TaskCreated` с привязкой к `on_chain_id`; уведомлений нет.
- Предодобренный allowance `500`: задачи на `20` и `10` создаются сразу одной транзакцией; `480` снова требует approve; `470` (равно остатку) проходит сразу; неотправленные запросы не меняют состояние.
- Создание без токенов: approve проходит, второй `POST` → `502` (revert симуляции), задача не создаётся.
- Валидация `POST /api/tasks`: границы title (3..200), `amount` (0, отрицательный, >18 знаков, >30 цифр, не число, null), `delivery_period_days` (0, 366), описание >5000 → `422`; отсутствующие обязательные поля → `422`.
- Допустимые граничные значения (title 3/200, description 5000, amount `1e-12`, days 1/365, Unicode-заголовок, значения по умолчанию) проходят схему и возвращают шаг approve без создания задачи.
- `GET /api/tasks`: фильтр по статусу, сортировка newest-first, пагинация `limit/offset`, пустая страница за пределами списка; невалидные `status`, `limit`, `offset` → `422`.
- Точное форматирование дробной суммы (`0.000000000000000001`) в полях задачи и `on_chain`, возврат средств после отмены.

### `test_e2e_workflow.py` — 10 проверок
- **Accept:** заказчик не может взять свою задачу (`409`); арбитр (админ контракта) получает revert (`502 Arbiter cannot trade`); фрилансер получает `acceptTask`-транзакцию, после неё статус `in_progress`, `freelancer_wallet`, `accept_tx_hash`, `accepted_at`, on-chain deadline; повторный accept другим/заказчиком → `409`; событие `TaskAccepted`; уведомление заказчику; деньги остаются в escrow.
- **Submit → revision → submit → approve:** проверка прав и валидации (`403`, `422` на пустые/длинные/NUL-заметки); транзакции `submitWork`/`requestRevision` с декодированием аргументов; статусы, дедлайны (`block.timestamp + 2 days`), история oldest-first, уведомления обеим сторонам; ошибки неполной оплаты (`approve requires full balance 100`, `409`); `approveAndPay` на полную сумму без тела; события `TaskPaid` + `Workflow`; итоговые статусы, балансы (customer 900, freelancer 100), on-chain состояние, финальные уведомления; терминальная задача отклоняет все дальнейшие действия (`409`).
- **Dispute + частичный resolve:** спор из `submitted` заказчиком; проверка прав/валидации `resolve` (не-арбитр `403`, отсутствие/превышение `pay_amount` → `409`, отрицательные/нечисловые → `422`); `resolveDispute` от арбитра с `pay_amount=20.5`; статус `completed`, `paid='20.5'`, `refund='29.5'`, история, on-chain `balance=0`, балансы (customer `979.5`, freelancer `20.5`), события `TaskPaid` + `Workflow(completed)` + `Workflow(disputed)`, уведомления (включая `№id · Арбитр вынес решение`); повторный resolve → `409`.
- **Dispute из revision + полный resolve:** спор фрилансером после запрошенной доработки; выплата полной суммы (refund `0`, сообщение без `and ... refunded`), история и события, уведомления.
- **Dispute из in_progress + нулевая выплата:** спор фрилансером до сдачи; resolve с `pay_amount=0`: полный возврат заказчику, `paid='0'`, `refund` равен сумме, `TaskPaid` с `paid=0`, уведомления.
- **Cancel accepted-задачи:** только заказчик (`403` иначе); до дедлайна контракт ревертит `Cannot cancel` (`502`); после сдвига времени `cancelTask` проходит: статус `cancelled`, `settle_tx_hash`, on-chain `balance=0`, возврат бюджета заказчику, событие `TaskCancelled`, уведомление, повторная отмена/accept/approve → `409`.
- **Cancel open-задачи:** сразу без ожидания; проверка прав; событие `TaskCancelled` и возврат средств; терминальные ошибки для cancel/workflow/claim.
- **Claim по таймауту:** claim в `in_progress` → `409`; после submit до истечения 48ч — revert симуляции; не-исполнитель → `403`; после `evm_increaseTime` `claimAfterTimeout` проходит: статус `completed`, `paid=11`, `refund=0`, событие `TimeoutClaimed`, уведомление только фрилансеру, повторный claim → `409`.
- **Истёкшие дедлайны:** submit после delivery deadline → `502 Delivery expired`; revision/dispute после review deadline → `502 Review expired`; при этом approve после review deadline ещё проходит (контракт это не проверяет).
- **Ошибки маршрутов workflow:** неизвестное действие → `422` по path-параметру; пустое/пробельное/слишком длинное/NUL тело → `422`; несуществующая задача → `404`; невалидный id → `422`; действия на `open`-задаче возвращают ожидаемые `403`/`409` и не меняют состояние.

### `test_e2e_indexer.py` — 4 проверки
- `POST /api/indexer/sync` (без авторизации) → `200 {'block_number': int}`, номер блока не меньше head и не убывает; `POST /api/indexer/import-tasks` → `200 {'status':'ok'}`; GET на них → `405`.
- `GET /api/events`: структура каждого события, известные имена, контракт token/escrow, сортировка по `block_number` desc, `Transfer`-событие покупки с `task_id=None`; фильтр `?task_id=` возвращает события задачи, несуществующий id → `[]`, нечисловой → `422`.
- Импорт задачи нерегистрированного кошелька: «сырые» покупка, approve и `createTask` через Anvil; sync сохраняет лог, но задача не создаётся; после регистрации кошелька `import-tasks` создаёт задачу из on-chain состояния (`create_tx_hash=None`, поля суммы/описания/дедлайна), меняет баланс; события доступны по `task_id`; повторные sync/import не дублируют задачу и события; импортированную задачу можно принять.
- Идемпотентность: многократные sync/import не добавляют дубли событий и задач.

---

## Frontend-тесты (46 проверок)

### `test_frontend_server.py` — 45 проверок
Поднимается реальный `node frontend/server.js` на свободном порту.

- Статика: `/`, `/index.html` (включая query-строку), `style.css`, `api.js`, `app.js`, `demo.js`, `scene.js`, `wind.js`, изображения `*.jpg`, `katana.svg`, `seal.svg` — `200`, правильный `Content-Type`, `X-Content-Type-Options: nosniff`, содержимое совпадает с файлом в `public/`, без `Cache-Control`.
- Корневая страница отдаёт HTML-оболочку со ссылками на `app.js` и `scene.js`.
- Неизвестные и небезопасные пути (`/nope.html`, `/package.json`, `/server.js`, `/public/index.html`, `/foo/bar.js`, `/api`, traversal-варианты `%2e%2e`, `..%2f`, NUL-байт и т.п.) → `404`, без утечки содержимого.
- Директории и dot-файлы не листингуются; нормализованные `/.`, `/%2e`, `/..` отдают только `index.html`.
- Прокси `/api/*` на живой backend: `/api/health`, `/api/info`, `/api/tokens/price`, `/api/tasks?limit=2&offset=0` совпадают с прямыми ответами; `Cache-Control: no-store`; ошибки валидации `422` пробрасываются как есть.
- Прокси с телом и заголовками: `POST /api/auth/register` → `201`, `GET /api/users/me` с `X-API-Token` → `200`; без/с неверным токеном → `403` с оригинальным JSON; `POST /api/auth/login` ротирует токен; невалидный JSON → `422`; `404` и `405` backend пробрасываются; `POST /api/tokens/buy` с телом возвращает unsigned-транзакцию.
- Недоступный backend (второй экземпляр сервера с закрытым портом): `/api/health` и `POST /api/tasks/confirm` → `502 {"error":"Нет связи с API. Проверьте запуск бэкенда."}`, при этом статика продолжает отдаваться, неизвестные файлы → `404`.

### `test_frontend_node.py` — 1 проверка
- Запуск существующего набора `node --test` в `frontend/`: код возврата `0`, парсинг сводки, `fail 0`, `pass >= 16`, все тесты прошли.
