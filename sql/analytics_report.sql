-- Analytical report query executed by FastAPI against SQLite.
-- Monetary fields are stored in integer kopeks and converted to rubles at the query boundary.
-- FIFO allocations are pre-computed chronologically from the beginning of history,
-- so filtering by :date_from / :date_to never corrupts batch consumption order.

WITH fifo_by_sale AS (
    SELECT
        fa.sale_id,
        SUM(fa.quantity * fa.unit_cost_kopeks) AS fifo_cogs_kopeks
    FROM fifo_allocations AS fa
    GROUP BY fa.sale_id
)
SELECT
    s.id AS sale_id,
    s.sale_date,
    s.marketplace,
    p.id AS product_id,
    p.name AS product_name,
    s.quantity,
    ROUND(s.unit_price_kopeks / 100.0, 2) AS unit_price,
    ROUND((s.quantity * s.unit_price_kopeks) / 100.0, 2) AS revenue,
    ROUND(COALESCE(f.fifo_cogs_kopeks, 0) / 100.0, 2) AS fifo_cogs,
    ROUND(COALESCE(e.commission_kopeks, 0) / 100.0, 2) AS commission,
    ROUND(COALESCE(e.logistics_kopeks, 0) / 100.0, 2) AS logistics,
    ROUND(COALESCE(e.ads_kopeks, 0) / 100.0, 2) AS ads,
    ROUND((COALESCE(e.commission_kopeks, 0) + COALESCE(e.logistics_kopeks, 0) + COALESCE(e.ads_kopeks, 0)) / 100.0, 2) AS total_expenses,
    ROUND(
        (
            (s.quantity * s.unit_price_kopeks)
            - COALESCE(f.fifo_cogs_kopeks, 0)
            - (COALESCE(e.commission_kopeks, 0) + COALESCE(e.logistics_kopeks, 0) + COALESCE(e.ads_kopeks, 0))
        ) / 100.0,
        2
    ) AS net_profit
FROM sales AS s
JOIN products AS p ON p.id = s.product_id
LEFT JOIN fifo_by_sale AS f ON f.sale_id = s.id
LEFT JOIN sale_expenses AS e ON e.sale_id = s.id
WHERE (:date_from IS NULL OR s.sale_date >= :date_from)
  AND (:date_to IS NULL OR s.sale_date <= :date_to)
ORDER BY s.sale_date ASC, s.id ASC;
