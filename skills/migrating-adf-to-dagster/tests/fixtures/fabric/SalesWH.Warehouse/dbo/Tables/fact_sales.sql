CREATE TABLE [dbo].[fact_sales] (
    [order_id] INT NOT NULL,
    [customer_id] INT NULL,
    [order_date] DATE NULL,
    [amount] DECIMAL (18, 2) NULL
);
