"""Deterministic FIFO cost allocation engine (integer kopeks internally)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any


class InsufficientStockError(ValueError):
    """Raised when a sale cannot be covered by prior purchase batches."""


@dataclass
class BatchAllocation:
    sale_id: int
    batch_id: int
    purchase_date: str
    quantity: int
    unit_cost_kopeks: int


def to_kopeks(rubles: float | int) -> int:
    """Convert ruble amount to integer kopeks without float drift."""
    return int(round(float(rubles) * 100))


def to_rubles(kopeks: int) -> float:
    """Convert integer kopeks to rounded rubles at API boundary."""
    return round(kopeks / 100.0, 2)


def compute_fifo_allocations(
    batches: list[dict[str, Any]],
    sales: list[dict[str, Any]],
) -> tuple[list[BatchAllocation], dict[int, int]]:
    """Compute chronological FIFO allocations across all products.

    Returns:
        allocations: list of BatchAllocation records per sale
        remaining_by_batch: mapping batch_id -> remaining quantity
    """
    batches_by_product: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for b in sorted(batches, key=lambda x: (x["purchase_date"], x["id"])):
        batches_by_product[int(b["product_id"])].append(
            {
                "id": int(b["id"]),
                "purchase_date": str(b["purchase_date"]),
                "remaining": int(b["quantity"]),
                "unit_cost_kopeks": int(b["unit_cost_kopeks"]),
            }
        )

    sales_sorted = sorted(sales, key=lambda x: (x["sale_date"], x["id"]))
    allocations: list[BatchAllocation] = []

    for sale in sales_sorted:
        pid = int(sale["product_id"])
        sale_date = str(sale["sale_date"])
        need = int(sale["quantity"])
        product_batches = batches_by_product[pid]

        available_as_of_date = sum(
            b["remaining"] for b in product_batches if b["purchase_date"] <= sale_date
        )
        if available_as_of_date < need:
            raise InsufficientStockError(
                f"Недостаточно остатков для товара #{pid} на дату {sale_date}: "
                f"нужно {need} шт., доступно {available_as_of_date} шт."
            )

        for b in product_batches:
            if need == 0:
                break
            if b["purchase_date"] > sale_date or b["remaining"] <= 0:
                continue
            take = min(need, b["remaining"])
            b["remaining"] -= take
            need -= take
            allocations.append(
                BatchAllocation(
                    sale_id=int(sale["id"]),
                    batch_id=b["id"],
                    purchase_date=b["purchase_date"],
                    quantity=take,
                    unit_cost_kopeks=b["unit_cost_kopeks"],
                )
            )

    remaining_by_batch: dict[int, int] = {}
    for product_batches in batches_by_product.values():
        for b in product_batches:
            remaining_by_batch[b["id"]] = b["remaining"]

    return allocations, remaining_by_batch
