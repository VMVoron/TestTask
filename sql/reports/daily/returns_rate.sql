WITH totals AS (
    SELECT hub_id, metric_date, SUM(returns) AS returned, SUM(shipments) AS shipped
    FROM metrics_daily GROUP BY hub_id, metric_date
)
SELECT hub_id, metric_date, 1.0 * returned / NULLIF(shipped, 0) AS return_rate
FROM totals;
