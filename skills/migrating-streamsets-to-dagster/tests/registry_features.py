"""Which templates PR #135 changes the installed dagster-community-components has (released as 0.10.227; 0.10.226 has none of them).

Tests that run a generated project on one of these routes skip when the installed registry lacks the change, so CI on the released 0.10.226 stays green
while the converter already emits the new fields (generated projects pin >=0.10.227). Each check looks at the field or behaviour itself, not a version string."""
from __future__ import annotations



def mongo_offset_type() -> bool:
    from dagster_community_components import MongodbReaderComponent
    return "offset_type" in MongodbReaderComponent.model_fields


def s3_addressing_style() -> bool:
    from dagster_community_components.resources.aws_s3_resource.component import S3ResourceComponent
    return "addressing_style" in S3ResourceComponent.model_fields


def es_numeric_initial_offset() -> bool:
    from dagster_community_components import ElasticsearchReaderComponent
    try:
        ElasticsearchReaderComponent.model_validate({"asset_name": "a", "index_name": "i", "offset_field": "ts", "initial_offset": 1})
        return True
    except Exception:
        return False


def databricks_insert_by_name() -> bool:
    """dataframe_to_databricks inserts by column name, adds missing columns (merge_schema) and creates the table on a first append."""
    import importlib.util
    spec = importlib.util.find_spec("dagster_community_components.assets.sinks.dataframe_to_databricks.component")
    if spec is None or not spec.origin:
        return False
    with open(spec.origin, encoding="utf-8") as fh:
        src = fh.read()
    return "ADD COLUMNS" in src and "INSERT INTO {target} ({names})" in src
