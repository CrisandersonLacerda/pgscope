-- Seed a database with the problems pgscope is meant to find.
--
-- Used by CI and handy locally:
--   createdb pgscope_test && psql -d pgscope_test -f tests/fixtures/seed.sql
--
-- Kept small enough to run in seconds; the bloat check needs a table above its
-- 100 MB floor, so run it with a lowered threshold when testing that one:
--   pgscope scan --include-expensive --config tests/fixtures/low-thresholds.toml

CREATE EXTENSION IF NOT EXISTS pgstattuple;

DROP TABLE IF EXISTS orders, customers CASCADE;
DROP SEQUENCE IF EXISTS almost_full;

CREATE TABLE customers (
    id     serial PRIMARY KEY,
    name   text,
    region text
);

CREATE TABLE orders (
    id          bigserial PRIMARY KEY,
    customer_id int REFERENCES customers (id),   -- deliberately unindexed
    total       numeric,
    note        text
);

INSERT INTO customers (name, region)
SELECT 'customer ' || g, (ARRAY['north', 'south', 'east'])[1 + g % 3]
  FROM generate_series(1, 20000) g;

INSERT INTO orders (customer_id, total, note)
SELECT 1 + (g % 20000), (g % 997)::numeric, repeat('padding', 20)
  FROM generate_series(1, 120000) g;

-- A large index nothing ever reads.
CREATE INDEX idx_orders_note ON orders (note);

-- A redundant copy of the primary key index.
CREATE INDEX idx_customers_id_dup ON customers (id);

-- A sequence about to exhaust the int4 range.
CREATE SEQUENCE almost_full AS integer START 2100000000;
SELECT nextval('almost_full');

-- Churn, so dead tuples and bloat have somewhere to accumulate.
UPDATE orders SET total = total + 1 WHERE id % 2 = 0;

-- Sequential scans on a table with no useful index.
SELECT count(*) FROM orders WHERE note LIKE '%zzz%';
SELECT count(*) FROM orders WHERE note LIKE '%qqq%';
SELECT count(*) FROM orders WHERE total > 500;

-- customers is analysed, orders deliberately is not: stale_statistics should fire.
ANALYZE customers;
