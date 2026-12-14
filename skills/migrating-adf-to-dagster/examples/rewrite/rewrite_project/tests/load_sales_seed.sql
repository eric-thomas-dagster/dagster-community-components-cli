CREATE SCHEMA dbo;
CREATE TABLE dbo.fact_sales (sale_id INTEGER, product_id INTEGER, amount DECIMAL(10, 2));
INSERT INTO dbo.fact_sales VALUES (1, 10, 9.99), (2, 11, 20.00), (3, 10, 5.00);
