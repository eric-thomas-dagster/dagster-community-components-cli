# Corpus

Gathered with `gh search code '<term>' --extension slp` (terms: `snap_map`, `class_id`, `link_map`, `com-snaplogic-snaps`; GitHub returns at most 100 hits per query) and fetched with `gh api` (raw contents). Searches were spaced at least 7 seconds apart. Union: 102 distinct file paths in 24 repositories; at most 5 files per repository were downloaded (66 files; 65 parse, 1 is invalid JSON).

Location: `~/snaplogic-corpus/` (outside this directory): `files/*.slp` and `manifest.json` (repository, path, license as reported by the GitHub API, bytes, sha256 per file). Repository names appear only in that manifest.

Licensing: only one source repository reports a license (Apache-2.0); the rest report none, so their files are not redistributed here and only the Apache-2.0 files are committed as fixtures (`tests/fixtures/NOTICE.md`).

Bias to keep in mind: public repositories are mostly vendor demos, training exercises, CI/CD tests and a recent wave of AI-agent examples. A single repository contributes up to 5 files, so one repository can still weigh on a percentage. Nothing here has been split into training and held-out sets yet; when a converter exists, decide the split before reading failures, and report the held-out number.

Rebuild: rerun the searches, `gh api -H 'Accept: application/vnd.github.raw' repos/<owner>/<repo>/contents/<path>`, then `snaplogic-to-dagster inventory ~/snaplogic-corpus/files --out reference/snap-frequency.md`.
