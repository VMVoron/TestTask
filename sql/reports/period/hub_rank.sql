SELECT hub_id, SUM(revenue) AS revenue,
       RANK() OVER (ORDER BY SUM(revenue) DESC) AS position_no
FROM metrics_daily
GROUP BY hub_id;
