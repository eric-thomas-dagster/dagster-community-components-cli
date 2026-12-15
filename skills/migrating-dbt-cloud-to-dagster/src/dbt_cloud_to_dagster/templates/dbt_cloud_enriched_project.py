"""The fallback base for a migrated dbt project whose manifest has content the official DbtProjectComponent cannot show.

Written by dbt-cloud-to-dagster (migrating-dbt-cloud-to-dagster skill) only when a project has exposures, metrics or semantic
models. The default stays dagster_dbt.DbtProjectComponent (DbtCloudProjectComponent in dbt_cloud_project.py). This one uses the
registry's EnrichedDbtProjectComponent, a DbtProjectComponent subclass whose opt-in options the converter turns on to match:
exposures as assets downstream of their models, metric and semantic-model definitions as asset metadata. It has more you can
turn on by hand: `dbt_docs_url`, `derive_freshness_policies`, `emit_contract_checks`, `external_packages` (dbt Mesh) and
`defer_config` (--state/--defer). dbt runs the same way; the job tags work the same way.

Importing the registry module patches two dagster-dbt internals (see its source), which is why this lives in its own file:
projects on the official component never import it.
"""
from dagster_community_components.assets.dbt.enriched_dbt_project.component import EnrichedDbtProjectComponent

# the module path, not `dagster_community_components.EnrichedDbtProjectComponent`: the package's top-level names are lazy
# stubs (cheap component discovery), and a stub cannot be subclassed
from .dbt_cloud_project import DbtCloudJobTags


class DbtCloudEnrichedProjectComponent(DbtCloudJobTags, EnrichedDbtProjectComponent):
    """The registry's EnrichedDbtProjectComponent that also applies the `dbt_cloud/cli_args` and `dbt_cloud/env` run tags."""
