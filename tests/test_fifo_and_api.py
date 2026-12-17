"""Automated tests for FIFO engine, date-filter invariants, and API endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import init_and_seed
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    db_file = tmp_path / "test_expim.db"
    init_and_seed(db_file)
    app = create_app(db_path=db_file)
    with TestClient(app) as tc:
        yield tc


def test_seed_fifo_totals(client: TestClient) -> None:
    res = client.get("/api/analytics")
    assert res.status_code == 200
    kpis = res.json()["kpis"]
    assert kpis["revenue"] == 6900.0
    assert kpis["fifo_cogs"] == 4000.0
    assert kpis["expenses"] == 1290.0
    assert kpis["net_profit"] == 1610.0
    assert kpis["margin_pct"] == 23.33
    assert kpis["inventory_qty"] == 4
    assert kpis["inventory_value"] == 2800.0


def test_period_filter_preserves_chronological_fifo(client: TestClient) -> None:
    # 05.12 sale consumed 1x800 + 1x1000. So 06.12 WB sale MUST cost 1000 (not 800).
    res = client.get("/api/analytics?date_from=2026-12-06&date_to=2026-12-07")
    assert res.status_code == 200
    data = res.json()
    kpis = data["kpis"]
    assert kpis["revenue"] == 3900.0
    assert kpis["fifo_cogs"] == 2200.0
    assert kpis["expenses"] == 740.0
    assert kpis["net_profit"] == 960.0
    wb_sale = data["sales"][0]
    assert wb_sale["marketplace"] == "WB"
    assert wb_sale["fifo_cogs"] == 1000.0


def test_add_purchase_and_sale_recalculates_inventory(client: TestClient) -> None:
    r1 = client.post(
        "/api/purchases",
        json={"purchase_date": "2026-12-08", "product_id": 1, "quantity": 2, "unit_cost": 1200},
    )
    assert r1.status_code == 201

    # Sell 2 units of Товар А: 1 left from 03.12 (1000) + 1 from 08.12 (1200) = 2200 FIFO
    r2 = client.post(
        "/api/sales",
        json={
            "sale_date": "2026-12-09",
            "marketplace": "Ozon",
            "product_id": 1,
            "quantity": 2,
            "unit_price": 1600,
            "commission": 320,
            "logistics": 100,
            "ads": 80,
        },
    )
    assert r2.status_code == 201

    kpis = client.get("/api/analytics").json()["kpis"]
    assert kpis["fifo_cogs"] == 6200.0
    assert kpis["inventory_qty"] == 4  # 1 unit of A (1200) + 3 units of B (600 each = 1800)
    assert kpis["inventory_value"] == 3000.0


def test_backdated_purchase_triggers_fifo_rebuild(client: TestClient) -> None:
    # Insert cheaper batch on 2026-12-02 (before 05.12 sale): 1 unit at 500
    r = client.post(
        "/api/purchases",
        json={"purchase_date": "2026-12-02", "product_id": 1, "quantity": 1, "unit_cost": 500},
    )
    assert r.status_code == 201

    # Now 05.12 sale (2 units) consumes 01.12 (800) + 02.12 (500) = 1300 instead of 1800
    sales = client.get("/api/analytics").json()["sales"]
    assert sales[0]["fifo_cogs"] == 1300.0
    assert sales[0]["net_profit"] == 1150.0


def test_overselling_returns_400_and_keeps_db_clean(client: TestClient) -> None:
    r = client.post(
        "/api/sales",
        json={
            "sale_date": "2026-12-09",
            "marketplace": "WB",
            "product_id": 1,
            "quantity": 10,
            "unit_price": 1500,
            "commission": 150,
            "logistics": 50,
            "ads": 50,
        },
    )
    assert r.status_code == 400
    kpis = client.get("/api/analytics").json()["kpis"]
    assert kpis["revenue"] == 6900.0
    assert kpis["inventory_qty"] == 4


def test_idempotent_mock_marketplace_sync(client: TestClient) -> None:
    res = client.post("/api/sync-mocks")
    assert res.status_code == 200
    body = res.json()
    assert body["imported"] == 0
    assert body["skipped_duplicates"] == 3
    kpis = client.get("/api/analytics").json()["kpis"]
    assert kpis["revenue"] == 6900.0
    assert kpis["net_profit"] == 1610.0
