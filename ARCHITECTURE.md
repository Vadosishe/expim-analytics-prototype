# Архитектура системы управленческой аналитики (Задание №1)

## 1. Общая схема архитектуры

Система разделена на четыре независимых слоя: сбор сырых событий из API маркетплейсов, нормализация и учётное ядро с расчётом FIFO, аналитические витрины и интерфейсы/внешние модули.

```mermaid
flowchart LR
    subgraph MP["Внешние источники (API)"]
        OZ["Ozon Seller API"]
        WB["Wildberries API"]
    end

    subgraph INGEST["Слой сбора (Ingest)"]
        COL["Коллекторы + Retry/Backoff"]
        RAW[("raw_marketplace_events\n(JSONB + payload_hash)")]
    end

    subgraph CORE["Учётное ядро (PostgreSQL)"]
        MAP["Нормализатор и\nSKU-маппинг"]
        LEDGER[("products, purchase_batches,\nsales, sale_expenses")]
        FIFO["FIFO Engine\n(fifo_allocations)"]
    end

    subgraph SERVING["Отчётность и модули"]
        API["FastAPI REST API\n+ SQL-витрины"]
        UI["Веб-кабинет\nруководителя"]
        EXT["Будущие модули:\nWMS / AI-ассистент / Алерты"]
    end

    OZ --> COL
    WB --> COL
    COL --> RAW
    RAW --> MAP
    MAP --> LEDGER
    LEDGER --> FIFO
    FIFO --> API
    API --> UI
    LEDGER -. "события / read-витрины" .-> EXT
```

---

## 2. Структура базы данных (ERD)

Полный SQL DDL для PostgreSQL вынесен в [sql/schema.sql](sql/schema.sql).

```mermaid
erDiagram
    products ||--o{ marketplace_sku_map : "маппинг площадок"
    products ||--o{ purchase_batches : "партии закупки"
    products ||--o{ sales : "продажи"
    sales ||--o| sale_expenses : "расходы МП"
    sales ||--o{ returns : "возвраты"
    sales ||--o{ fifo_allocations : "списания"
    purchase_batches ||--o{ fifo_allocations : "источник партии"
    purchase_batches ||--o{ returns : "возврат в остатки"

    products {
        bigint id PK
        text internal_sku UK
        text name
    }
    marketplace_sku_map {
        bigint id PK
        bigint product_id FK
        text marketplace
        text external_sku
    }
    purchase_batches {
        bigint id PK
        bigint product_id FK
        date purchase_date
        int quantity
        numeric unit_cost
    }
    sales {
        bigint id PK
        text external_operation_id UK
        date sale_date
        text marketplace
        bigint product_id FK
        int quantity
        numeric unit_price
        text status
    }
    sale_expenses {
        bigint id PK
        bigint sale_id FK
        numeric commission
        numeric logistics
        numeric ads
    }
    fifo_allocations {
        bigint id PK
        bigint sale_id FK
        bigint batch_id FK
        int quantity
        numeric unit_cost
    }
    returns {
        bigint id PK
        bigint sale_id FK
        date return_date
        int quantity
        numeric return_logistics_cost
        text condition
        bigint restocked_batch_id FK
    }
```

---

## 3. Разбор ключевых требований из ТЗ

### 3.1. Закупки по разным ценам и расчёт себестоимости по FIFO
Каждая закупка создаёт отдельную запись в `purchase_batches` со своей датой и ценой (`unit_cost`). Себестоимость продаж считается не «в лоб» при рендере дашборда, а фиксируется в таблице-связке `fifo_allocations` (какая продажа сколько штук и из какой именно партии списала).

Это решает сразу две задачи:
- **Неразрывность при фильтрации по датам:** если руководитель открывает отчёт за `06.12–07.12`, система всё равно знает, что партия от `01.12` (800 ₽) уже была списана продажей `05.12`, поэтому продажа `06.12` честно получает себестоимость `1 000 ₽` из партии `03.12`.
- **Прозрачная детализация:** в интерфейсе и аудите видно, из каких партий сложилась себестоимость каждой продажи и сколько денег осталось лежать на складе по каждой партии.

### 3.2. Один товар на Ozon и WB под разными идентификаторами
В ядре используется единый внутренний справочник `products` (`internal_sku`). Все внешние идентификаторы площадок (`nmId`, `sku`, `offer_id`, баркоды) вынесены в таблицу `marketplace_sku_map` с уникальным ключом `(marketplace, external_sku)`. При импорте отчётов Ozon и WB коллектор резолвит внешний SKU во внутренний `product_id`, поэтому управленческая аналитика и остатки по товару сразу сходятся в единой точке.

### 3.3. Связь поступлений, продаж, возвратов и расходов
- **Поступления и продажи** связываются через `fifo_allocations` (многие-ко-многим с хронологическим списанием).
- **Расходы маркетплейсов** (`commission`, `logistics`, `ads`, `other_fees`) привязываются к конкретной операции продажи (`sale_expenses.sale_id`), а не «размазываются» по товару. За счёт этого не возникает дублирования расходов при джойнах.
- **Возвраты** вынесены в отдельную таблицу `returns` (`sale_id`, `return_date`, `quantity`, `return_logistics_cost`, `condition`, `restocked_batch_id`). Если товар вернулся годным (`resellable`), создаётся или пополняется партия возврата с исходной себестоимостью для последующего FIFO-списания; если товар бракованный (`defective`), стоимость списывается в убыток, а обратная логистика фиксируется в расходах.

### 3.4. Интеграция с API Ozon и Wildberries и обновления задним числом
- Входящие данные сначала сохраняются в `raw_marketplace_events` с ключом идемпотентности `(marketplace, external_operation_id)` и `payload_hash` (SHA-256 от полезной нагрузки).
- Коллекторы ходят в API с перекрывающимся окном (например, последние 14 дней). Если маркетплейс задним числом уточнил комиссию, логистику или статус заказа, меняется `payload_hash`, строка в `sales` / `sale_expenses` обновляется через `UPSERT`, а для затронутого `product_id` (начиная с минимальной изменённой даты) запускается пересчёт `fifo_allocations`.

### 3.5. Подключение новых модулей без переделки ядра
- **Складской учёт / WMS и закупки:** подключаются к `products` и `purchase_batches` (добавляются статусы приёмки, склады, резервы).
- **Автоматизация и алерты:** подписываются на доменные события (`sale_recorded`, `low_stock`, `negative_margin`) или читают готовые SQL-витрины.
- **ИИ-ассистент / аналитический агент:** ходит через read-only слой к тем же SQL-витринам и `API` (например, отвечает собственнику в Telegram, почему просела маржа по конкретному SKU), не трогая учётную логику и формулы расчёта.

---

## 4. Обоснование технических решений
- **PostgreSQL + отдельный ledger `fifo_allocations` (в прототипе SQLite):** ACID-транзакции критичны для денег и товарных остатков; предрасчёт аллокаций убирает тяжёлые оконные рекурсии из пользовательских отчётов.
- **Python + FastAPI:** единый стек и для API-кабинета, и для будущих воркеров интеграций с Ozon/WB, и для AI-агентов, с жёсткой валидацией схем через Pydantic.
- **SQL-отчётность через CTE ([sql/analytics_report.sql](sql/analytics_report.sql)):** `fifo_allocations` и `sale_expenses` агрегируются до соединения с `sales`, что гарантирует отсутствие «размножения строк» при `JOIN`.
