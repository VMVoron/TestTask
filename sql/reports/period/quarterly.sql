SELECT hub_id, CAST(DATE_TRUNC('quarter', metric_date) AS DATE) AS quarter_start,
       SUM(shipments) AS shipments, SUM(returns) AS returns, SUM(revenue) AS revenue
FROM metrics_daily
GROUP BY hub_id, 2;
