"""The suite runs only local fixtures, so it opts in to execution for the subprocess tools it drives (airflow_ir.py, airflow_truth.py, the parity runners). The safety guard itself stays on in
every child (loopback only, credentials removed); tests of the opt-in gate delete this variable explicitly."""
import os

os.environ.setdefault("AF_MIGRATION_EXECUTE", "1")
# The shim tests pin the plain-Python service calls their fixtures were written against; the registry-resource default (`--service-calls registry`) has its own tests,
# which pass the flag explicitly (tests/test_databricks_and_safety.py).
os.environ.setdefault("AIRFLOW_MIGRATION_SERVICE_CALLS", "shims")
