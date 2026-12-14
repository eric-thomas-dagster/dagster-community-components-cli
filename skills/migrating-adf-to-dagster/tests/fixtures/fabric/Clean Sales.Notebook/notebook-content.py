# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {"name": "synapse_pyspark"},
# META   "dependencies": {"lakehouse": {"default_lakehouse_name": "SalesLH"}}
# META }

# PARAMETERS CELL ********************

run_date = "2026-01-01"

# CELL ********************

df = spark.read.option("header", True).csv("Files/raw/product.csv")
df.write.mode("overwrite").saveAsTable("product_clean")

