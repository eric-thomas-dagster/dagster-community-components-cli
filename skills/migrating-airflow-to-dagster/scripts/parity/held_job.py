"""A job the harness already built, handed to `dagster.execute_job` in the same process: `execute_job` takes a reconstructable job, and with the in-process executor it rebuilds it here, in this
process, by name. No subprocess imports this module, so the job object is the one the harness loaded (same definitions, same sandbox)."""

JOBS: dict = {}


def get(name: str):
    return JOBS[name]
