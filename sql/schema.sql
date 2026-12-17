-- Production PostgreSQL DDL for EXPIM Management Analytics (Task 1)
-- Supports: multi-price purchase batches, Ozon/WB SKU mapping, FIFO allocations,
-- backdated marketplace updates, and pluggable future modules (WMS, AI, alerts).

CREATE TABLE products (
    id              BIGSERIAL PRIMARY KEY,
    internal_sku    TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    category        TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE marketplace_sku_map (
    id                  BIGSERIAL PRIMARY KEY,
    product_id          BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    marketplace         TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    external_sku        TEXT NOT NULL,
    external_offer_id   TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (marketplace, external_sku)
);

CREATE TABLE purchase_batches (
    id              BIGSERIAL PRIMARY KEY,
    product_id      BIGINT NOT NULL REFERENCES products(id),
    purchase_date   DATE NOT NULL,
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost       NUMERIC(12, 2) NOT NULL CHECK (unit_cost >= 0),
    supplier        TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_purchase_batches_fifo
    ON purchase_batches (product_id, purchase_date, id);

CREATE TABLE sales (
    id                      BIGSERIAL PRIMARY KEY,
    external_operation_id   TEXT UNIQUE, -- Idempotency key for Ozon/WB API sync
    sale_date               DATE NOT NULL,
    marketplace             TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    product_id              BIGINT NOT NULL REFERENCES products(id),
    quantity                INTEGER NOT NULL CHECK (quantity > 0),
    unit_price              NUMERIC(12, 2) NOT NULL CHECK (unit_price >= 0),
    status                  TEXT NOT NULL DEFAULT 'delivered' CHECK (status IN ('delivered', 'returned', 'cancelled')),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_sales_period
    ON sales (sale_date, marketplace, product_id);

CREATE TABLE sale_expenses (
    id              BIGSERIAL PRIMARY KEY,
    sale_id         BIGINT NOT NULL UNIQUE REFERENCES sales(id) ON DELETE CASCADE,
    commission      NUMERIC(12, 2) NOT NULL DEFAULT 0,
    logistics       NUMERIC(12, 2) NOT NULL DEFAULT 0,
    ads             NUMERIC(12, 2) NOT NULL DEFAULT 0,
    other_fees      NUMERIC(12, 2) NOT NULL DEFAULT 0
);

CREATE TABLE fifo_allocations (
    id              BIGSERIAL PRIMARY KEY,
    sale_id         BIGINT NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    batch_id        BIGINT NOT NULL REFERENCES purchase_batches(id),
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost       NUMERIC(12, 2) NOT NULL CHECK (unit_cost >= 0),
    total_cost      NUMERIC(14, 2) GENERATED ALWAYS AS (quantity * unit_cost) STORED
);

CREATE INDEX idx_fifo_allocations_sale ON fifo_allocations (sale_id);
CREATE INDEX idx_fifo_allocations_batch ON fifo_allocations (batch_id);

CREATE TABLE returns (
    id                      BIGSERIAL PRIMARY KEY,
    sale_id                 BIGINT NOT NULL REFERENCES sales(id),
    return_date             DATE NOT NULL,
    quantity                INTEGER NOT NULL CHECK (quantity > 0),
    return_logistics_cost   NUMERIC(12, 2) NOT NULL DEFAULT 0,
    condition               TEXT NOT NULL CHECK (condition IN ('resellable', 'defective')),
    restocked_batch_id      BIGINT REFERENCES purchase_batches(id),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_returns_sale ON returns (sale_id);

-- Staging & sync observability for Task 3 (API integrations + backdated updates)
CREATE TABLE raw_marketplace_events (
    id                      BIGSERIAL PRIMARY KEY,
    marketplace             TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    external_operation_id   TEXT NOT NULL,
    event_type              TEXT NOT NULL,
    payload_json            JSONB NOT NULL,
    payload_hash            TEXT NOT NULL,
    event_date              DATE NOT NULL,
    fetched_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (marketplace, external_operation_id)
);

CREATE TABLE sync_jobs (
    id              BIGSERIAL PRIMARY KEY,
    marketplace     TEXT NOT NULL,
    window_from     DATE NOT NULL,
    window_to       DATE NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    rows_fetched    INTEGER NOT NULL DEFAULT 0,
    rows_updated    INTEGER NOT NULL DEFAULT 0,
    error_message   TEXT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ
);
