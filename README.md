# vg2c

Generate a standalone NG-ICMPCS SOIMS v1.5 project from an exported SQLPathFinder text workflow or a native VG2 file. Conversion is deterministic and uses no model or live data service.

## Convert a workflow

The converter supports Python 3.8 and later. Use a maintained Python release for new installations. In PowerShell, from this checkout, install into a virtual environment once.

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
- JMP and JSL steps are ignored, including script assets. Provide current CSVs for any dependent reports. Unported Windows commands raise NotImplementedError at their original position in legacy_win.py. HTML uses pandas tables and Jinja2. Legacy R plots and custom layout styling require review. Mongo extraction stops explicitly pending a reader mapping. Check the generated README for external scripts, additional configuration and mounts.

Both test and production modes can contact real services. Never use either mode as a dry run. Supply secrets through the environment. Configure technical alert recipients in datasyncx.yaml and site recipients in CONFIG/email_list.txt. Verify site mounts and history before enabling writes.

See the [generated CSR example](dist/NGICMPCS_CSR_IAM_V2/main.py) and its [five query modules](dist/NGICMPCS_CSR_IAM_V2/query/).

## Translation pipeline

Follow `convert_file()` in `src/vg2c/project.py` for the full conversion. It checks the destination, then passes each stage's result to the next.

1. **Load** — `source.py` decodes a TXT file or the bytes exported by `native.py`. Both paths use the same SPFSQL parser and return tasks plus any embedded query names.
2. **Normalize** — `workflow/reader.py` pairs IF/ELSE, RUN-LOOP, FOR-LOOP and macro boundaries, keeps row bindings local to each branch and assigns query names. `workflow/patterns.py` recognizes command sequences such as MMS delivery and atomic history updates. The result is an ordered tree of steps defined in `workflow/model.py`. This stage has no dependency on emitters.
3. **Plan** — `planner.py` walks the steps through `emitters/translator.py`. Control emitters visit nested steps in order. `context.py` collects statements and runtime helpers, and its `FrameStore` tracks filenames and branch visibility. `emitters/query.py` builds each query module using the SQL transformations in `sql.py`. The planner checks which Python names are read before finalizing the `ProjectPlan` in `plan.py`.
4. **Generate** — `generator.py` copies the scaffold, renders templates, checks Python syntax and runs Ruff in a temporary directory. It consumes only the plan and project name.
5. **Publish** — `project.py` renames the staged directory into place after all checks pass.

### Reading the CSR example

The raw-data check encloses screening and history deduplication. A skipped query leaves an empty DataFrame for later row checks. The two candidate checks stay separate. The first controls CSR, reporting and history. The second controls MMS. The CSR email sits outside the AED switch, so disabling AED still allows the report. An empty run reaches normal completion with `candidates=0`.

### Adding a utility

1. Choose a module under `emitters/`. Define the typed runtime function as a static method on its translator and keep runtime imports inside that method. See `Archive` in `emitters/files.py` for an example.
2. Subclass `Translator[Task]`, declare the accepted command aliases in `kinds`, and implement `emit(task, ctx)`. Use `ctx.frame` for DataFrames, `ctx.path` for translated paths, and `ctx.add(ctx.call(self.copy_files, ...))` to include a helper once and emit its call.
3. Defining the class registers its own `kinds` automatically. If you create a new module, import it in `emitters/__init__.py`. Duplicate aliases fail at import time. Add an offline conversion test covering the generated call and its runtime effect.

Each conversion takes a snapshot of the registered classes. For isolated tests, define a subclass with `registry=my_registry` and pass that registry to `plan_workflow`. For a sequence of commands, recognize the sequence in `workflow/patterns.py` and test its position in the normalized workflow. Register structured nodes by type and commands by alias. Unknown raw commands produce a review note and an explicit runtime failure.

### What gets copied into the generated project

`Copy.copy_files` is the single source of the signature and implementation for COPY, SPFCOPY and ROBOCOPY. The planner checks each call against its signature and registers the function by name. The renderer extracts the complete function declaration for `ops.py`, leaving out the class and decorator. Every use in `main.py` calls `ops.copy_files(...)`. Unused helpers are omitted. Two different implementations claiming the same name stop conversion.

The offline test `test_copy_aliases_share_one_runtime_declaration` builds a three-command example and checks the shared declaration and transferred files.

Workflow-specific code such as CSR field mappings still uses templates, because its Python expressions depend on the input workflow. Follow the template paths beside the calls in the emitters. `templates/ops.py.j2` includes the CSR, MMS, report and history implementations from `templates/partials/`. The site helpers come from `partials/site.py.j2` in `main.py.j2`. Each query uses `query_step.py.j2`.

The export check requires a purpose docstring for each generated class and function. Its 750-line implementation budget excludes compatibility imports and one documentation line per definition.

### Type checking

`Translator[Task]` handles utility commands, `Translator[Stage]` handles queries and `Translator[Action]` handles CSR and MMS. Control blocks own their children. The registry dispatches these different input types at runtime.

Strict mypy checks the converter and static Python templates. Generated operations inherit the method annotations, and query parameters distinguish DataFrames, the site, recipients and configuration. The converter can generate a project without importing pandas or deployment services.

## Batches, files and reporting

Both `FOR-LOOP` and `RUN-LOOP` close with `END-LOOP` and generate Python `for` loops. They can nest. For example, `{FOR-LOOP} 0 4 2 1` visits 4, 2 and 0. Add `N` to count upward. The suffix selects local `<<<spf-loop-ctr-1>>>`, start, end and step substitutions. Counter and step also support `-int`. Version 2 accepts fractional steps and skips zero steps. Version 1 runs once at the start value.

A RUN-LOOP binds each consecutive DataFrame slice to the named batch input. Its optional fourth argument `Y` logs a failed batch and continues. Otherwise errors propagate. A simple query sequence ending in local SmartAppend collects frames in order and concatenates once. The converter removes a reset and redundant nonempty check only for a recognized temporary accumulator. Local appends retain duplicate observations. Site history still deduplicates. Incremental remote lists such as `ids.csv->10` issue separate reads for groups of distinct non-null values. Repeated occurrences share the same chunk.

Computed projections stay in SQL. SQLite queries can use built-in functions, `CASE`, arithmetic, concatenation, `STDEV`, `VAR`, selected percentiles, `JsonValue`, `JsonKeyValPair`, `SPFRegexSearch`, `SPFRegexReplace` and `SPFPrepLikeValue`. `SPFWriteLOBToFile` writes only within the run directory. The generator adds extension modules only when referenced.

Terminal named queries write to the run-specific `<site>/output/<timestamp>` folder. TAB exports use tabs. For a relative external table, a file produced in the current run takes precedence over `<site>/input/<filename>`. Configure the documented mount variables for absolute Windows locations. Review the intended recipients in `CONFIG/email_list.txt` before enabling any report.

See the [fixture compatibility report](docs/fixture-compatibility-report.md) for the offline evidence, assumptions about SQLite aggregates, and external CSV and workbook requirements.

## Offline verification

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m mypy
.\.venv\Scripts\python.exe -m pytest -q tests/test_converter.py
.\.venv\Scripts\python.exe -m ruff check src/vg2c tests/test_converter.py tests/deployment
```

Set VG2C_ICMPCS_TXT to the path of an archived ICMPCS.txt if it is absent from the checkout. The paired CWFNCO export test looks for the adjacent NGICMPCS_CWFNCO_CSR_IAM repository. Set VG2C_NATIVE_TESTS=1 to exercise export-only transcription on Windows for the paired VG2 and the user's local sqlpathfinder_vg2_examples folder. The tests compile generated modules and exercise selected paths with local temporary files, pandas, SQLite and mocked integrations.

The old translate/compiler API was removed. The companion app and its tests remain on that API pending separate migration. The converter tests and wheel check are independent of the companion.
