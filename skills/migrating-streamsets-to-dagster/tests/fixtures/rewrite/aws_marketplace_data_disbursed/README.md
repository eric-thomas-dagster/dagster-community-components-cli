# Rewrite-route fixture: "AWS Marketplace Data - Disbursed"

A rewrite of the fixture pipeline `tests/fixtures/sdc/AWS Marketplace Data - Disbursed.json`, written by Claude by following the prompt that
`streamsets-to-dagster prompt` generated for it (2026-12-14), then accepted by `streamsets-to-dagster accept` (8 of 8 gates). `tests/test_rewrite.py` copies it into a
temporary project (`src/rwfix/`) and runs the gates on it, and on broken copies of it, to check that each gate rejects what it should.

- `aws_marketplace_data_disbursed.py`: the unit module (header docstring accounting for every stage, error handling, trigger and retry).
- `test_aws_marketplace_data_disbursed_behavior.py`: the behavior test the rewrite gate runs (an in-memory S3 stand-in and SQLite).
