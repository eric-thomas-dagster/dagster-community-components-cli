INSERT INTO mart.daily_orders
SELECT order_date, count(*) AS n, sum(amount) AS revenue
FROM raw.orders
WHERE order_date = '{{ ds }}'
GROUP BY order_date;
