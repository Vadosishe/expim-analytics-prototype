# Архитектура системы управленческой аналитики (Задание 1)

## 1. Общая схема

Система разделена на четыре слоя: сбор сырых данных из API маркетплейсов, нормализация и учётное ядро с расчётом FIFO, слой отчётности и подключаемые модули.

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

## 2. Структура базы данных (ERD)

Полный SQL DDL для PostgreSQL лежит в [sql/schema.sql](sql/schema.sql).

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

## 3. Как закрываются требования из ТЗ

### Закупки по разным ценам и FIFO
Каждая закупка пишется отдельной строкой в `purchase_batches` со своей датой и ценой (`unit_cost`). При проведении продаж алгоритм FIFO записывает списания в таблицу `fifo_allocations`: какая продажа, сколько штук и из какой партии взяла.

Когда руководитель фильтрует отчёт, например, за `06.12–07.12`, база уже знает, что партия от `01.12` (800 ₽) была списана продажей `05.12`. Поэтому продажа `06.12` получает себестоимость `1 000 ₽` из партии `03.12`. В интерфейсе и при аудите по этой таблице сразу видно, из каких партий сложилась себестоимость каждой продажи и сколько осталось по каждой партии на складе.

### Один товар с разными артикулами на Ozon и WB
В ядре заведён единый справочник `products` (`internal_sku`). Все внешние артикулы площадок (`nmId`, `sku`, `offer_id`) лежат в `marketplace_sku_map` с уникальным ограничением `(marketplace, external_sku)`. При импорте отчётов внешний идентификатор переводится во внутренний `product_id`, поэтому продажи и остатки по одному товару собираются вместе вне зависимости от площадки.

### Связь поступлений, продаж, возвратов и расходов
- Поступления и продажи связаны через `fifo_allocations` (одна продажа может списать товар из нескольких партий).
- Расходы площадок (`commission`, `logistics`, `ads`, `other_fees`) привязаны к конкретной продаже через `sale_expenses.sale_id`, а не к товару или площадке в целом. За счёт этого расходы не дублируются при джойнах.
- Возвраты вынесены в отдельную таблицу `returns` (`sale_id`, `return_date`, `quantity`, `return_logistics_cost`, `condition`, `restocked_batch_id`). Если товар вернулся годным (`resellable`), он возвращается в остатки по исходной себестоимости; если бракованным (`defective`), стоимость списывается в убыток, а обратная логистика ложится в расходы.

### Интеграция с API Ozon и WB и правки задним числом
Входящие операции сначала складываются в `raw_marketplace_events` с ключом идемпотентности `(marketplace, external_operation_id)` и хэшем `payload_hash` (SHA-256 от ответа API). Коллекторы регулярно перечитывают последние 14 дней. Если маркетплейс задним числом изменил комиссию, логистику или статус заказа, `payload_hash` меняется, запись в `sales` / `sale_expenses` обновляется, а `fifo_allocations` пересчитывается для затронутого товара с даты изменения.

### Подключение новых модулей без переделки основы
- Складской учёт (WMS) и модуль закупок работают поверх `products` и `purchase_batches` (добавляются статусы приёмки, склады, резервы).
- Автоматизация и уведомления подписываются на события ядра (`sale_recorded`, `low_stock`, `negative_margin`) или читают готовые SQL-витрины.
- ИИ-ассистенты ходят в read-only витрины или API (например, отвечают в Telegram, почему просела маржа по SKU), не вмешиваясь в учётную логику и расчёт денег.

## 4. Обоснование технических решений
- PostgreSQL (в прототипе SQLite) и таблица `fifo_allocations`: для денег и остатков нужны транзакции, а предрасчёт списаний убирает тяжёлые рекурсивные запросы из пользовательских отчётов.
- Python и FastAPI: один стек для API кабинета, воркеров интеграции с Ozon/WB и будущих скриптов автоматизации, с проверкой входных схем через Pydantic.
- SQL-отчётность через CTE ([sql/analytics_report.sql](sql/analytics_report.sql)): `fifo_allocations` и `sale_expenses` агрегируются до соединения с `sales`, чтобы избежать умножения строк при `JOIN`.
