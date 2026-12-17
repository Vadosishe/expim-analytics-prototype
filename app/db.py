"""SQLite storage (integer kopeks), mock marketplace sync, FIFO rebuild, and analytics."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.fifo import InsufficientStockError, compute_fifo_allocations, to_kopeks, to_rubles

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT_DIR / "expim.db"
ANALYTICS_SQL_PATH = ROOT_DIR / "sql" / "analytics_report.sql"
MOCK_FILES = (
    ROOT_DIR / "data" / "mock_ozon.json",
    ROOT_DIR / "data" / "mock_wb.json",
)

SQLITE_DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    internal_sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS marketplace_sku_map (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    marketplace TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    external_sku TEXT NOT NULL,
    UNIQUE (marketplace, external_sku)
);

CREATE TABLE IF NOT EXISTS purchase_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    purchase_date TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost_kopeks INTEGER NOT NULL CHECK (unit_cost_kopeks >= 0)
);

CREATE INDEX IF NOT EXISTS idx_purchase_batches_fifo
    ON purchase_batches (product_id, purchase_date, id);

CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_operation_id TEXT UNIQUE,
    sale_date TEXT NOT NULL,
    marketplace TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_kopeks INTEGER NOT NULL CHECK (unit_price_kopeks >= 0)
);

CREATE INDEX IF NOT EXISTS idx_sales_period
    ON sales (sale_date, marketplace, product_id);

CREATE TABLE IF NOT EXISTS sale_expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL UNIQUE REFERENCES sales(id) ON DELETE CASCADE,
    commission_kopeks INTEGER NOT NULL DEFAULT 0,
    logistics_kopeks INTEGER NOT NULL DEFAULT 0,
    ads_kopeks INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fifo_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    batch_id INTEGER NOT NULL REFERENCES purchase_batches(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost_kopeks INTEGER NOT NULL CHECK (unit_cost_kopeks >= 0)
);
"""


def get_connection(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def sync_marketplace_mocks_conn(conn: sqlite3.Connection) -> dict[str, int]:
    """Idempotently import operations from mock_ozon.json and mock_wb.json using SKU mapping."""
    imported = 0
    skipped = 0

    for mock_path in MOCK_FILES:
        if not mock_path.exists():
            continue
        payload = json.loads(mock_path.read_text(encoding="utf-8"))
        marketplace = payload["marketplace"]
        for op in payload.get("operations", []):
            ext_op_id = op["external_operation_id"]
            sku_row = conn.execute(
                "SELECT product_id FROM marketplace_sku_map WHERE marketplace = ? AND external_sku = ?",
                (marketplace, op["external_sku"]),
            ).fetchone()
            if not sku_row:
                raise ValueError(f"Не найден SKU {op['external_sku']} для площадки {marketplace}")

            cur = conn.execute(
                """
                INSERT INTO sales (
                    external_operation_id, sale_date, marketplace, product_id, quantity, unit_price_kopeks
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_operation_id) DO NOTHING
                """,
                (
                    ext_op_id,
                    op["operation_date"],
                    marketplace,
                    int(sku_row["product_id"]),
                    int(op["quantity"]),
                    to_kopeks(op["unit_price"]),
                ),
            )
            if cur.rowcount == 0:
                skipped += 1
                continue

            sale_id = int(cur.lastrowid)
            exp = op.get("expenses", {})
            conn.execute(
                """
                INSERT INTO sale_expenses (sale_id, commission_kopeks, logistics_kopeks, ads_kopeks)
                VALUES (?, ?, ?, ?)
                """,
                (
                    sale_id,
                    to_kopeks(exp.get("commission", 0)),
                    to_kopeks(exp.get("logistics", 0)),
                    to_kopeks(exp.get("ads", 0)),
                ),
            )
            imported += 1

    if imported > 0:
        rebuild_fifo(conn)
    return {"imported": imported, "skipped_duplicates": skipped}


def sync_marketplace_mocks(db_path: Path = DEFAULT_DB_PATH) -> dict[str, int]:
    with get_connection(db_path) as conn:
        return sync_marketplace_mocks_conn(conn)


def init_and_seed(db_path: Path = DEFAULT_DB_PATH, force_reset: bool = False) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(SQLITE_DDL)
        existing = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        if existing > 0 and not force_reset:
            return

        conn.executescript(
            """
            DELETE FROM fifo_allocations;
            DELETE FROM sale_expenses;
            DELETE FROM sales;
            DELETE FROM purchase_batches;
            DELETE FROM marketplace_sku_map;
            DELETE FROM products;
            DELETE FROM sqlite_sequence;
            """
        )

        conn.execute(
            "INSERT INTO products (internal_sku, name) VALUES ('SKU-A', 'Товар А'), ('SKU-B', 'Товар Б')"
        )
        conn.execute(
            """
            INSERT INTO marketplace_sku_map (product_id, marketplace, external_sku) VALUES
            (1, 'Ozon', 'OZON-1001'),
            (1, 'WB',   'WB-8801'),
            (2, 'Ozon', 'OZON-1002'),
            (2, 'WB',   'WB-8802')
            """
        )
        conn.execute(
            """
            INSERT INTO purchase_batches (product_id, purchase_date, quantity, unit_cost_kopeks) VALUES
            (1, '2026-12-01', 1, ?),
            (1, '2026-12-03', 3, ?),
            (2, '2026-12-04', 5, ?)
            """,
            (to_kopeks(800), to_kopeks(1000), to_kopeks(600)),
        )
        sync_marketplace_mocks_conn(conn)
        rebuild_fifo(conn)


def rebuild_fifo(conn: sqlite3.Connection) -> dict[int, int]:
    batches = [
        dict(r)
        for r in conn.execute(
            "SELECT id, product_id, purchase_date, quantity, unit_cost_kopeks FROM purchase_batches"
        ).fetchall()
    ]
    sales = [
        dict(r)
        for r in conn.execute(
            "SELECT id, sale_date, marketplace, product_id, quantity, unit_price_kopeks FROM sales"
        ).fetchall()
    ]
    allocations, remaining_by_batch = compute_fifo_allocations(batches, sales)
    conn.execute("DELETE FROM fifo_allocations")
    conn.executemany(
        "INSERT INTO fifo_allocations (sale_id, batch_id, quantity, unit_cost_kopeks) VALUES (?, ?, ?, ?)",
        [(a.sale_id, a.batch_id, a.quantity, a.unit_cost_kopeks) for a in allocations],
    )
    return remaining_by_batch


def add_purchase(
    db_path: Path,
    purchase_date: str,
    product_id: int,
    quantity: int,
    unit_cost: float,
) -> int:
    with get_connection(db_path) as conn:
        prod = conn.execute("SELECT id FROM products WHERE id = ?", (product_id,)).fetchone()
        if not prod:
            raise ValueError(f"Товар #{product_id} не найден")
        cur = conn.execute(
            "INSERT INTO purchase_batches (product_id, purchase_date, quantity, unit_cost_kopeks) VALUES (?, ?, ?, ?)",
            (product_id, purchase_date, quantity, to_kopeks(unit_cost)),
        )
        rebuild_fifo(conn)
        return int(cur.lastrowid)


def add_sale(
    db_path: Path,
    sale_date: str,
    marketplace: str,
    product_id: int,
    quantity: int,
    unit_price: float,
    commission: float,
    logistics: float,
    ads: float,
) -> int:
    with get_connection(db_path) as conn:
        prod = conn.execute("SELECT id FROM products WHERE id = ?", (product_id,)).fetchone()
        if not prod:
            raise ValueError(f"Товар #{product_id} не найден")
        cur = conn.execute(
            "INSERT INTO sales (sale_date, marketplace, product_id, quantity, unit_price_kopeks) VALUES (?, ?, ?, ?, ?)",
            (sale_date, marketplace, product_id, quantity, to_kopeks(unit_price)),
        )
        sale_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO sale_expenses (sale_id, commission_kopeks, logistics_kopeks, ads_kopeks) VALUES (?, ?, ?, ?)",
            (sale_id, to_kopeks(commission), to_kopeks(logistics), to_kopeks(ads)),
        )
        try:
            rebuild_fifo(conn)
        except InsufficientStockError:
            conn.rollback()
            raise
        return sale_id


def get_analytics(
    db_path: Path,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    report_sql = ANALYTICS_SQL_PATH.read_text(encoding="utf-8")
    with get_connection(db_path) as conn:
        products = [
            dict(r)
            for r in conn.execute("SELECT id, internal_sku, name FROM products ORDER BY id").fetchall()
        ]
        batches = [
            dict(r)
            for r in conn.execute(
                """
                SELECT pb.id, pb.product_id, p.name AS product_name, pb.purchase_date,
                       pb.quantity, pb.unit_cost_kopeks
                FROM purchase_batches AS pb
                JOIN products AS p ON p.id = pb.product_id
                ORDER BY pb.purchase_date ASC, pb.id ASC
                """
            ).fetchall()
        ]
        all_sales = [
            dict(r)
            for r in conn.execute(
                "SELECT id, sale_date, marketplace, product_id, quantity, unit_price_kopeks FROM sales"
            ).fetchall()
        ]
        _, remaining_by_batch = compute_fifo_allocations(batches, all_sales)

        sales_rows = [
            dict(r)
            for r in conn.execute(
                report_sql, {"date_from": date_from or None, "date_to": date_to or None}
            ).fetchall()
        ]

        alloc_rows = conn.execute(
            """
            SELECT fa.sale_id, fa.batch_id, pb.purchase_date, fa.quantity, fa.unit_cost_kopeks
            FROM fifo_allocations AS fa
            JOIN purchase_batches AS pb ON pb.id = fa.batch_id
            ORDER BY pb.purchase_date ASC, fa.id ASC
            """
        ).fetchall()

        alloc_by_sale: dict[int, list[dict[str, Any]]] = {}
        for ar in alloc_rows:
            sid = int(ar["sale_id"])
            qty = int(ar["quantity"])
            unit_kop = int(ar["unit_cost_kopeks"])
            alloc_by_sale.setdefault(sid, []).append(
                {
                    "batch_id": int(ar["batch_id"]),
                    "purchase_date": ar["purchase_date"],
                    "quantity": qty,
                    "unit_cost": to_rubles(unit_kop),
                    "subtotal": to_rubles(qty * unit_kop),
                }
            )

        for sr in sales_rows:
            sr["allocations"] = alloc_by_sale.get(int(sr["sale_id"]), [])

        inventory_by_product: dict[int, dict[str, Any]] = {
            p["id"]: {
                "product_id": p["id"],
                "product_name": p["name"],
                "remaining_qty": 0,
                "remaining_value_kopeks": 0,
            }
            for p in products
        }
        enriched_batches: list[dict[str, Any]] = []
        for b in batches:
            rem = remaining_by_batch.get(int(b["id"]), 0)
            unit_kop = int(b["unit_cost_kopeks"])
            rem_val_kop = rem * unit_kop
            pid = int(b["product_id"])
            inventory_by_product[pid]["remaining_qty"] += rem
            inventory_by_product[pid]["remaining_value_kopeks"] += rem_val_kop
            enriched_batches.append(
                {
                    "id": int(b["id"]),
                    "product_id": pid,
                    "product_name": b["product_name"],
                    "purchase_date": b["purchase_date"],
                    "quantity": int(b["quantity"]),
                    "remaining_qty": rem,
                    "unit_cost": to_rubles(unit_kop),
                    "total_cost": to_rubles(int(b["quantity"]) * unit_kop),
                    "remaining_value": to_rubles(rem_val_kop),
                }
            )

        revenue = round(sum(float(r["revenue"]) for r in sales_rows), 2)
        cogs = round(sum(float(r["fifo_cogs"]) for r in sales_rows), 2)
        commission = round(sum(float(r["commission"]) for r in sales_rows), 2)
        logistics = round(sum(float(r["logistics"]) for r in sales_rows), 2)
        ads = round(sum(float(r["ads"]) for r in sales_rows), 2)
        expenses = round(commission + logistics + ads, 2)
        net_profit = round(revenue - cogs - expenses, 2)
        margin_pct = round((net_profit / revenue) * 100, 2) if revenue > 0 else 0.0
        inv_qty = sum(v["remaining_qty"] for v in inventory_by_product.values())
        inv_val = to_rubles(sum(v["remaining_value_kopeks"] for v in inventory_by_product.values()))

        by_product_map: dict[int, dict[str, Any]] = {
            p["id"]: {
                "product_id": p["id"],
                "product_name": p["name"],
                "sold_qty": 0,
                "revenue": 0.0,
                "fifo_cogs": 0.0,
                "expenses": 0.0,
                "net_profit": 0.0,
                "margin_pct": 0.0,
                "remaining_qty": inventory_by_product[p["id"]]["remaining_qty"],
                "remaining_value": to_rubles(inventory_by_product[p["id"]]["remaining_value_kopeks"]),
            }
            for p in products
        }
        for r in sales_rows:
            item = by_product_map[int(r["product_id"])]
            item["sold_qty"] += int(r["quantity"])
            item["revenue"] = round(item["revenue"] + float(r["revenue"]), 2)
            item["fifo_cogs"] = round(item["fifo_cogs"] + float(r["fifo_cogs"]), 2)
            item["expenses"] = round(item["expenses"] + float(r["total_expenses"]), 2)
            item["net_profit"] = round(item["net_profit"] + float(r["net_profit"]), 2)
        for item in by_product_map.values():
            item["margin_pct"] = (
                round((item["net_profit"] / item["revenue"]) * 100, 2)
                if item["revenue"] > 0
                else 0.0
            )

        by_mp_map: dict[str, dict[str, Any]] = {
            mp: {
                "marketplace": mp,
                "sold_qty": 0,
                "revenue": 0.0,
                "fifo_cogs": 0.0,
                "commission": 0.0,
                "logistics": 0.0,
                "ads": 0.0,
                "expenses": 0.0,
                "net_profit": 0.0,
                "margin_pct": 0.0,
            }
            for mp in ("Ozon", "WB")
        }
        for r in sales_rows:
            item = by_mp_map[r["marketplace"]]
            item["sold_qty"] += int(r["quantity"])
            item["revenue"] = round(item["revenue"] + float(r["revenue"]), 2)
            item["fifo_cogs"] = round(item["fifo_cogs"] + float(r["fifo_cogs"]), 2)
            item["commission"] = round(item["commission"] + float(r["commission"]), 2)
            item["logistics"] = round(item["logistics"] + float(r["logistics"]), 2)
            item["ads"] = round(item["ads"] + float(r["ads"]), 2)
            item["expenses"] = round(item["expenses"] + float(r["total_expenses"]), 2)
            item["net_profit"] = round(item["net_profit"] + float(r["net_profit"]), 2)
        for item in by_mp_map.values():
            item["margin_pct"] = (
                round((item["net_profit"] / item["revenue"]) * 100, 2)
                if item["revenue"] > 0
                else 0.0
            )

        return {
            "products": products,
            "kpis": {
                "revenue": revenue,
                "fifo_cogs": cogs,
                "expenses": expenses,
                "commission": commission,
                "logistics": logistics,
                "ads": ads,
                "net_profit": net_profit,
                "margin_pct": margin_pct,
                "inventory_qty": inv_qty,
                "inventory_value": inv_val,
            },
            "by_product": list(by_product_map.values()),
            "by_marketplace": list(by_mp_map.values()),
            "sales": sales_rows,
            "purchases": enriched_batches,
        }
