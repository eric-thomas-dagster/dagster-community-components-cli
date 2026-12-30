{{ config(materialized='table', schema='gold') }}
select 1 as store_id, 'Lisbon' as city
