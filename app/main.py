"""FastAPI application for EXPIM Management Analytics prototype."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.db import (
    DEFAULT_DB_PATH,
    add_purchase,
    add_sale,
    get_analytics,
    init_and_seed,
    sync_marketplace_mocks,
)
from app.fifo import InsufficientStockError

DOCS_DIR = Path(__file__).resolve().parent.parent / "docs"


class PurchaseCreate(BaseModel):
    purchase_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)
    unit_cost: float = Field(..., ge=0)


class SaleCreate(BaseModel):
    sale_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    marketplace: Literal["Ozon", "WB"]
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)
    unit_price: float = Field(..., ge=0)
    commission: float = Field(0, ge=0)
    logistics: float = Field(0, ge=0)
    ads: float = Field(0, ge=0)


def create_app(db_path: Path = DEFAULT_DB_PATH) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        init_and_seed(db_path)
        yield

    application = FastAPI(title="EXPIM Analytics Prototype", lifespan=lifespan)
    application.state.db_path = db_path

    @application.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": "sqlite"}

    @application.get("/api/analytics")
    def analytics(
        date_from: str | None = Query(default=None),
        date_to: str | None = Query(default=None),
    ) -> dict:
        return get_analytics(application.state.db_path, date_from=date_from, date_to=date_to)

    @application.post("/api/purchases", status_code=201)
    def create_purchase(payload: PurchaseCreate) -> dict:
        try:
            pid = add_purchase(
                application.state.db_path,
                purchase_date=payload.purchase_date,
                product_id=payload.product_id,
                quantity=payload.quantity,
                unit_cost=payload.unit_cost,
            )
            return {"id": pid, "status": "created"}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/sales", status_code=201)
    def create_sale(payload: SaleCreate) -> dict:
        try:
            sid = add_sale(
                application.state.db_path,
                sale_date=payload.sale_date,
                marketplace=payload.marketplace,
                product_id=payload.product_id,
                quantity=payload.quantity,
                unit_price=payload.unit_price,
                commission=payload.commission,
                logistics=payload.logistics,
                ads=payload.ads,
            )
            return {"id": sid, "status": "created"}
        except (InsufficientStockError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/reset")
    def reset_demo() -> dict[str, str]:
        init_and_seed(application.state.db_path, force_reset=True)
        return {"status": "reset"}

    @application.post("/api/sync-mocks")
    def sync_mocks() -> dict[str, int]:
        return sync_marketplace_mocks(application.state.db_path)

    if DOCS_DIR.exists():
        application.mount("/", StaticFiles(directory=str(DOCS_DIR), html=True), name="static")

    return application


app = create_app()
