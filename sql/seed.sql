BEGIN;

INSERT INTO public.publication_period (start_date, end_date)
VALUES (DATE '2024-01-01', DATE '2025-12-31');

INSERT INTO public.hubs (hub_id, name, code, region, system_a, system_b)
SELECT id, 'Хаб ' || id, 'H' || lpad(id::text, 3, '0'),
       (ARRAY['Север', 'Юг', 'Запад', 'Восток', 'Центр'])[1 + (id - 1) % 5],
       10000 + id, 20000 + id
FROM generate_series(1, 40) AS hubs(id);

WITH daily AS (
    SELECT hub_id, p.start_date + n AS metric_date, category, price,
           (hub_id * 37 + n * 13 + k * 29) % 151 AS shipments,
           (hub_id + n + k) % 9 AS return_count
    FROM public.publication_period AS p
    CROSS JOIN generate_series(0, p.end_date - p.start_date) AS days(n)
    CROSS JOIN public.hubs
    CROSS JOIN (VALUES (1, 'Стандарт', 119.90), (2, 'Экспресс', 259.75),
                       (3, 'Габарит', 499.99)) AS categories(k, category, price)
    WHERE p.start_date + n <> p.end_date
      AND NOT (hub_id = 1 AND p.start_date + n = DATE '2024-01-15')
)
INSERT INTO public.metrics_daily (hub_id, metric_date, category, shipments, returns, revenue)
SELECT hub_id, metric_date, category, shipments, least(shipments, return_count),
       (shipments - least(shipments, return_count)) * price
FROM daily;

COMMIT;

ANALYZE public.hubs;
ANALYZE public.metrics_daily;
ANALYZE public.publication_period;
