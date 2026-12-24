BEGIN;

CREATE TABLE public.hubs (
    hub_id integer PRIMARY KEY,
    name text NOT NULL,
    code text NOT NULL UNIQUE,
    region text NOT NULL,
    system_a integer NOT NULL UNIQUE,
    system_b integer NOT NULL UNIQUE
);

CREATE TABLE public.metrics_daily (
    hub_id integer REFERENCES public.hubs (hub_id),
    metric_date date,
    category text,
    shipments integer NOT NULL CHECK (shipments >= 0),
    returns integer NOT NULL CHECK (returns >= 0 AND returns <= shipments),
    revenue decimal(16,2) NOT NULL CHECK (revenue >= 0),
    PRIMARY KEY (hub_id, metric_date, category)
);

CREATE TABLE public.publication_period (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date)
);

COMMIT;
