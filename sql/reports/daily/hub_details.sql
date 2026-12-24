SELECT m.hub_id, m.metric_date, h.name, h.code, h.region, m.category,
       m.shipments, m.returns, m.revenue
FROM metrics_daily AS m JOIN hubs AS h ON h.hub_id = m.hub_id;
