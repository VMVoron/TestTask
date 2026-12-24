WITH movements AS (
    SELECT hub_id, metric_date, category, 'Отгрузки' AS movement, shipments AS quantity
    FROM metrics_daily
    UNION
    SELECT hub_id, metric_date, category, 'Возвраты' AS movement, returns AS quantity
    FROM metrics_daily
)
SELECT hub_id, metric_date, category, movement, quantity FROM movements;
