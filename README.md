# vg2c

Generate a standalone NG-ICMPCS SOIMS v1.5 project from an exported SQLPathFinder text workflow or a native VG2 file. Conversion is deterministic and uses no model or live data service.

## Convert a workflow

Use Python 3.11 or later. In PowerShell, from this checkout, install into a virtual environment once.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\vg2c.exe .\CSR_IAM_v2.txt
.\.venv\Scripts\python.exe -m vg2c .\example.vg2 -o .\review --name NGICMPCS_EXAMPLE
```

On Windows, drop a file onto **convert.bat** or double-click it to open the file picker. It uses this checkout's .venv when present. The default destination is NGICMPCS_<NAME> next to the input. The optional -o argument specifies the exact directory. The converter refuses to overwrite a nonempty directory.

```python
from vg2c import convert_file

project = convert_file("workflow.txt", "review", script_name="NGICMPCS_EXAMPLE")
```

Native conversion needs the installed sqlpathfinder3.exe in SQLPATHFINDER_HOME or %USERPROFILE%\My Programs\SQLPathFinder3. The bridge calls only /SPFSQL=<temporary file> and never adds /RUN. It uses the author's enabled embedded query names and the installed view definitions. Text conversion needs no SQLPathFinder installation. Use a trusted source and review embedded code before deployment.

## What is generated

- `main.py` follows the VF entry point: `handle` announces invocation, sets up the ICMPCS site folder and timezone, and passes the SOIMS arguments and config to `_handle`. It appends one site-local VF_CE row in `finally` and lets failures propagate through DataSyncX. MAOATM mirroring is disabled. All three action switches default to N.
- Each business query has a numbered `query/qNN_*.py` module. `main.py` calls its `query_<name>` function directly and passes DataFrames between steps. Native embedded names take priority. TXT exports use output names or data sources when temporary filenames are machine-generated. Shared helpers infer pivot indexes and backfill missing SQLite inputs. SQL retains initial column subsets and folds repeated pass-through layers.
- `ops.py` loads site configuration and contains the workflow's operations. Recognized CSR blocks call AED only when both dCSR and dATTB are Y. AUTO_CONTAIN uses `lot_contain(lot, operation, dCCB)` per candidate; hold-only blocks use `lot_hold` with the configured category and note. No CSR result file is delivered. A configured report is independent of the AED switches.
- History updates replace HIST.txt atomically. MMS builds the mapped CSV directly in pandas when dMWF is Y. `function.py` uses a local Docker helper in test mode. The v1.5 production image supplies config, AED, Oracle and DataSyncX.
- Unknown Windows commands are inert stubs in legacy_win.py. JMP is omitted. HTML uses pandas tables and Jinja2. Legacy R plots and custom layout styling require review. Mongo extraction stops explicitly pending a reader mapping. Check the generated README for external scripts, additional configuration and mounts.

Both test and production modes can contact real services. Never use either mode as a dry run. Supply secrets through the environment. Configure technical alert recipients in datasyncx.yaml and site recipients in CONFIG/email_list.txt. Verify site mounts and history before enabling writes.

See the [generated CSR example](dist/NGICMPCS_CSR_IAM_V2/main.py) and its [five query modules](dist/NGICMPCS_CSR_IAM_V2/query/).

## Translation pipeline

`src/vg2c/project.py` coordinates four stages. Only the last stage writes to the output directory.

1. **Read the source.** `source/` obtains an SPFSQL export from native VG2 or reads a TXT export. Both use the same parser.
2. **Read the workflow.** `workflow/reader.py` traverses the source once and keeps row references local to each branch. In `emitters/control.py`, `Conditional` parses comparisons, pairs IF and ELSE bodies and emits their Python. `Loop` owns macro boundaries and iteration. Invalid nesting stops conversion. The SOIMS adapter supplies site setup and the run log. The recognized history transaction becomes one atomic update.
3. **Plan the Python project.** `emitters/planner.py` walks the blocks in source order. The registry selects a translator for each node. `queries/` prepares the SQL, input bindings and Python for one numbered module per business query. The resulting `ProjectPlan` contains the workflow, query modules, runtime helpers and deployment assets.
4. **Render and validate.** `generator/scaffold.py` copies static files, `generator/renderer.py` fills the templates and `generator/validate.py` checks Python syntax and runs Ruff. The converter publishes the staging directory only after these checks succeed.

### Reading the CSR example

The raw-data check encloses screening and history deduplication. A skipped query leaves an empty DataFrame for later row checks. The two candidate checks stay separate. The first controls CSR, reporting and history. The second controls MMS. The CSR email sits outside the AED switch, so disabling AED still allows the report. An empty run reaches normal completion with `candidates=0`.

### Adding a utility

1. Choose a module under `emitters/`. Define the typed runtime function as a static method on its translator and keep runtime imports inside that method. See `emitters/archive.py` for an example.
2. Subclass `Translator[Task]`, declare the accepted command aliases in `kinds`, and implement `emit(task, ctx)`. Use `ctx.frame` for DataFrames, `ctx.path` for translated paths, and `ctx.add(ctx.call(self.copy_files, ...))` to include a helper once and emit its call.
3. Add the translator to `emitters/registry.py`. Duplicate aliases are rejected. Add an offline conversion test covering the generated call and its runtime effect.

### What gets copied into the generated project

`Copy.copy_files` is the single source of the signature and implementation for COPY, SPFCOPY and ROBOCOPY. The planner checks each call against its signature and registers the function by name. The renderer extracts the complete function declaration for `ops.py`, leaving out the class and decorator. Every use in `main.py` calls `ops.copy_files(...)`. Unused helpers are omitted. Two different implementations claiming the same name stop conversion.

Run `python -m vg2c examples/copy.txt -o review-copy` to inspect [the three-command example](examples/copy.txt). Look for three calls in `review-copy/main.py` and one declaration in `review-copy/ops.py`.

Workflow-specific code such as CSR field mappings still uses templates, because its Python expressions depend on the input workflow.

### Type checking

`Translator[Task]` handles utility commands, `Translator[Stage]` handles queries and `Translator[Action]` handles CSR and MMS. Control blocks own their children. The registry dispatches these different input types at runtime.

Strict mypy checks the converter and static Python templates. Generated operations inherit the method annotations, and query parameters distinguish DataFrames, the site, recipients and configuration. The converter can generate a project without importing pandas or deployment services.

## Offline verification

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m mypy
.\.venv\Scripts\python.exe -m pytest -q tests/test_converter.py
.\.venv\Scripts\python.exe -m ruff check src/vg2c tests/test_converter.py tests/deployment
```

Set VG2C_ICMPCS_TXT to the path of an archived ICMPCS.txt if it is absent from the checkout. The paired CWFNCO export test looks for the adjacent NGICMPCS_CWFNCO_CSR_IAM repository. Set VG2C_NATIVE_TESTS=1 to exercise export-only transcription on Windows for the paired VG2 and the user's local sqlpathfinder_vg2_examples folder. The tests compile generated modules and exercise selected paths with local temporary files, pandas, SQLite and mocked integrations.

The old translate/compiler API was removed. The companion app and its tests remain on that API pending separate migration. The converter tests and wheel check are independent of the companion.
