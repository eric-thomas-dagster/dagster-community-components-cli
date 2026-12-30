{{ config(materialized='table') }}
select s.store_id, s.city, c.day, 10 as amount from {{ ref('platform', 'stores') }} s cross join {{ ref('calendar') }} c
