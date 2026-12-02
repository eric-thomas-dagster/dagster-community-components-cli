# Fixture provenance

`load_azurewasb_to_sf.slp` and `scd2_s3_to_sf.slp` are unmodified copies of two `.slp` exports from the public GitHub repository `SnapLogic/snowflake-elt-demo` (license: Apache-2.0 as reported by the GitHub API; sources: `Load AzureWASB to SF.slp` and `SCD2 - S3 to SF.slp`). They are committed because that license permits redistribution.

`mini_pipeline.slp` is hand-written to exercise the loader's branches (the fqid file shape, parameters, a goto link) and is not a SnapLogic export.

The rest of the corpus (other public repositories, most with no license declared) is not redistributed here. It lives outside the skill directory (`~/snaplogic-corpus`, see `docs/corpus.md`), and tests that read it skip when it is absent.

The `author` field of both exports was replaced with `redacted@example.com` (a personal email address of a vendor employee); nothing else was edited.
