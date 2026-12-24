SELECT hub_id, metric_date, category, revenue,
       RANK() OVER (PARTITION BY hub_id, metric_date ORDER BY revenue DESC) AS position_no
FROM metrics_daily;
