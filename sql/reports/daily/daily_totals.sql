SELECT hub_id, metric_date, SUM(shipments) AS shipments,
       SUM(returns) AS returns, SUM(revenue) AS revenue
FROM metrics_daily
GROUP BY hub_id, metric_date;
