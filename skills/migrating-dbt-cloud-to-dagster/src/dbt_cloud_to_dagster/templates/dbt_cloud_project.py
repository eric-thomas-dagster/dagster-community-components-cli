"""DbtProjectComponent with per-run dbt flags and environment variables, for jobs migrated from dbt Cloud.

dbt Core runs exactly as dagster-dbt runs it (`dbt build` on the selected models, tests as asset checks). The only addition:
a dbt Cloud job's own flags (`--full-refresh`, `--vars`, `--target`, `--threads`, ...) and its job-level environment
variable overrides travel as tags on the Dagster job that replaced it, and this component applies them to that run:

    dbt_cloud/cli_args: "--full-refresh --vars '{\"run_type\": \"full\"}'"   (shell syntax, only the flags in ALLOWED)
    dbt_cloud/env:      "DBT_SOURCE_DATABASE=RAW_BACKFILL"                   (shell-style NAME=value pairs, non-secret values only)

Written by dbt-cloud-to-dagster (migrating-dbt-cloud-to-dagster skill). A plain DbtProjectComponent subclass, the pattern in
dagster-dbt's docs for runtime configuration; remove it (use dagster_dbt.DbtProjectComponent) once no job sets these tags.
"""
import os
import shlex
from collections.abc import Iterator
from contextlib import contextmanager

import dagster as dg
from dagster_dbt import DbtCliResource, DbtProjectComponent

CLI_TAG = "dbt_cloud/cli_args"
ENV_TAG = "dbt_cloud/env"
ALLOWED_VALUE = {"--vars", "--target", "--threads", "--warn-error-options", "--indirect-selection", "--event-time-start", "--event-time-end"}
ALLOWED_BOOL = {"--full-refresh", "--fail-fast", "--warn-error", "--empty", "--store-failures", "--no-partial-parse"}


def parse_cli_tag(raw: str) -> list[str]:
    """The tag's flags, refusing anything outside the allow-list (selection stays Dagster's job)."""
    tokens = shlex.split(raw or "")
    out: list[str] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in ALLOWED_BOOL:
            out.append(t)
            i += 1
        elif t in ALLOWED_VALUE and i + 1 < len(tokens):
            out += [t, tokens[i + 1]]
            i += 2
        else:
            raise dg.Failure(f"{CLI_TAG}: flag {t!r} is not allowed (allowed: {sorted(ALLOWED_BOOL | ALLOWED_VALUE)})")
    return out


def parse_env_tag(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in shlex.split(raw or ""):
        name, eq, value = pair.partition("=")
        if not eq or not name.isidentifier():
            raise dg.Failure(f"{ENV_TAG}: expected NAME=value pairs, got {pair!r}")
        out[name] = value
    return out


@contextmanager
def _environ(overrides: dict[str, str]):
    old = {k: os.environ.get(k) for k in overrides}
    os.environ.update({k: str(v) for k, v in overrides.items()})
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class DbtCloudJobTags:
    """Mixin for a DbtProjectComponent subclass: applies the `dbt_cloud/cli_args` and `dbt_cloud/env` run tags."""

    def get_cli_args(self, context: dg.AssetExecutionContext) -> list[str]:
        args = list(super().get_cli_args(context))
        extra = parse_cli_tag(context.run.tags.get(CLI_TAG, ""))
        if extra:
            context.log.info(f"dbt flags from the migrated dbt Cloud job: {extra}")
        return args + extra

    def execute(self, context: dg.AssetExecutionContext, dbt: DbtCliResource) -> Iterator:
        env = parse_env_tag(context.run.tags.get(ENV_TAG, ""))
        if env:
            context.log.info(f"environment overrides from the migrated dbt Cloud job: {sorted(env)}")
        with _environ(env):
            yield from super().execute(context, dbt)


class DbtCloudProjectComponent(DbtCloudJobTags, DbtProjectComponent):
    """A dagster_dbt.DbtProjectComponent that also applies the `dbt_cloud/cli_args` and `dbt_cloud/env` run tags."""
