"""The rewrite route, shared by every platform these skills read (ADF, Synapse, Fabric here; SSIS in `ssis_to_dagster.rewrite`).

analyze (a facts-only spec per unit) -> prompt (instructions for Claude to write the unit from scratch) -> accept (gates) -> equivalence (against the converter's output).
The spec format is platform-neutral (`spec.py`); each platform writes its own builder (`adf_spec.py`, `ssis_to_dagster.rewrite.ssis_spec`). The converter stays the default and the fallback.
"""
