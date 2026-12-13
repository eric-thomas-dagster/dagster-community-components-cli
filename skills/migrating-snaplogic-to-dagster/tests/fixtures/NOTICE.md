# Fixture provenance

`load_azurewasb_to_sf.slp` and `scd2_s3_to_sf.slp` are unmodified copies of two `.slp` exports from the public GitHub repository `SnapLogic/snowflake-elt-demo` (license: Apache-2.0 as reported by the GitHub API; sources: `Load AzureWASB to SF.slp` and `SCD2 - S3 to SF.slp`). They are committed because that license permits redistribution.

`mini_pipeline.slp` is hand-written to exercise the loader's branches (the fqid file shape, parameters, a goto link) and is not a SnapLogic export.

The rest of the corpus (other public repositories, most with no license declared) is not redistributed here. It lives outside the skill directory (`~/snaplogic-corpus`, see `docs/corpus.md`), and tests that read it skip when it is absent.

The `author` field of both exports was replaced with `redacted@example.com` (a personal email address of a vendor employee); nothing else was edited.

`../synthetic/salesforce_synthetic.slp` and `../synthetic/sql_synthetic.slp` are hand-written (not SnapLogic exports). Their snap setting KEYS and value shapes are copied from public exports so the converter is tested on the real keys: Salesforce Read and Create from `cward-snaplogic/git-workflow-demo` (`First_Pipeline.slp`), Redshift Select/Execute and SQL Server Select from `JohnSamuels/CICD_Demo` (`3. Search Employee Data.slp`, `1. Load Employee Data.slp`). Labels, account names, object, table and SQL values are made up. They live outside this folder so the fixture coverage, inventory and snapshot tests over `fixtures/` are unchanged.
