# Corpus

**2026-12-14 rebuild (current).** Repositories found with `gh search code '<term>' --extension slp` (terms: `snap_map`, `class_id`, `link_map`, `com-snaplogic-snaps`, `com-snaplogic-pipeline`, `property_map`, `snode_id`, `class_fqid`, `error_behavior`, `param_table`; at most 100 hits per query, searches spaced 7 seconds apart) plus `gh search repos` (`snaplogic`, `snaplogic pipeline(s)`, `snaplogic-pipelines`, `snaplogic git`): 140 candidate repositories. Every `.slp` in each one was listed through the git trees API (so a repository is no longer capped at 5 files or at the code-search hit limit) and fetched raw: 249 files from 49 repositories (this repository's own copies excluded), 245 distinct by content; 235 parse, 10 are not a pipeline export (invalid JSON or not an object).

The first corpus (66 files from 24 repositories, at most 5 per repository) is a subset of this one.

Location: `~/snaplogic-corpus/` (outside this directory): `files/<sha256 prefix>.slp` and `manifest.json` (per file: sha256 prefix, bytes, and every repository / path / license it came from). Repository names appear only in that manifest.

Licensing: 4 files come from Apache-2.0 and 5 from MIT repositories; the rest report no license, so nothing here is redistributed: only the Apache-2.0 files committed earlier are fixtures (`tests/fixtures/NOTICE.md`).

Bias to keep in mind: public repositories are mostly vendor demos, training exercises, CI/CD tests and AI-agent examples; one repository now contributes up to 35 files, so a few repositories still weigh on a percentage. The converter was built from this corpus, so its numbers are training-set numbers, not held-out ones.

Rebuild: rerun the searches, list each repository's tree (`gh api repos/<owner>/<repo>/git/trees/<branch>?recursive=1`), fetch with `gh api -H 'Accept: application/vnd.github.raw' repos/<owner>/<repo>/contents/<path>`, then `snaplogic-to-dagster inventory ~/snaplogic-corpus/files --out reference/snap-frequency.md` and `tools/verdict_snapshot.py save`.
