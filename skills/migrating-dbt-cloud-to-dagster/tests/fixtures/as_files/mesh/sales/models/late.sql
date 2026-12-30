{{ config(enabled=true, materialized='ephemeral') }}
select * from {{ source('erp', 'orders') }}
