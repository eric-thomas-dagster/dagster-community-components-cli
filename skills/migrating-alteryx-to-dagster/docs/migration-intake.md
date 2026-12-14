# Migration intake: what to ask for

1. **The workflows.** Ask for:
   - `.yxmd` files;
   - `.yxwz` analytic apps;
   - `.yxmc` macros the workflows call;
   - or, best, `.yxzp` packages: an export with assets includes macros and small input files.
2. **Macros that live elsewhere.** Ask for the folder of shared macros, and pass it with `--macro-dir`. Stock Alteryx macros (Predictive Tools, etc.) are not shipped. Calls to them are stubs unless the `.yxmc` is provided.
3. **Data connections.** Ask for the list of DSNs and aliases (`aka:` names), the target database for each, and who owns credentials. The converter writes the environment variable names (`.env.example`), never values.
4. **Sample inputs and expected outputs.** For each workflow, ask for:
   - one run's input files;
   - the output files Alteryx produced from them (CSV/yxdb).

   These are the only real equivalence evidence. Without them, the conversion is tested against documented Alteryx behaviour only.
5. **Engine.** Ask whether workflows run on AMP or the original engine. Record order differs between them, and the converter follows the original engine's documented order (Join and Unique sorted by key).
6. **Scheduling.** Ask for Alteryx Server or Gallery schedules, and whether apps are run interactively (app questions have no Dagster counterpart yet; they become run config by hand).
