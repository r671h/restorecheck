-- Sample data for the demo: a small shop with customers, orders and order lines.
CREATE TABLE customers (
    id         integer PRIMARY KEY,
    email      text        NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE orders (
    id          integer PRIMARY KEY,
    customer_id integer       NOT NULL REFERENCES customers (id),
    total       numeric(10,2) NOT NULL,
    created_at  timestamptz   NOT NULL
);

CREATE TABLE order_lines (
    id       integer PRIMARY KEY,
    order_id integer NOT NULL REFERENCES orders (id),
    sku      text    NOT NULL,
    quantity integer NOT NULL CHECK (quantity > 0)
);

INSERT INTO customers (id, email)
SELECT g, 'customer' || g || '@example.com' FROM generate_series(1, 500) AS g;

INSERT INTO orders (id, customer_id, total, created_at)
SELECT g, 1 + g % 500, (g % 97) * 1.25, now() - (g % 72) * interval '1 hour'
FROM generate_series(1, 5000) AS g;

INSERT INTO order_lines (id, order_id, sku, quantity)
SELECT g, 1 + g % 5000, 'SKU-' || (g % 50), 1 + g % 3
FROM generate_series(1, 12000) AS g;
