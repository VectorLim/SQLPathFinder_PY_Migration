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
- Numbered `query/qNN_*.py` modules run business queries in order and log row counts. Shared helpers infer pivot indexes and backfill missing SQLite inputs. SQL retains initial column subsets and folds repeated pass-through layers.
- `ops.py` loads site configuration and contains the workflow's operations. Recognized CSR blocks call AED only when both dCSR and dATTB are Y. AUTO_CONTAIN uses `lot_contain(lot, operation, dCCB)` per candidate; hold-only blocks use `lot_hold` with the configured category and note. No CSR result file is delivered. A configured report is independent of the AED switches.
- History updates replace HIST.txt atomically. MMS builds the mapped CSV directly in pandas when dMWF is Y. `function.py` uses a local Docker helper in test mode. The v1.5 production image supplies config, AED, Oracle and DataSyncX.
- Unknown Windows commands are inert stubs in legacy_win.py. JMP is omitted. HTML uses pandas tables and Jinja2. Legacy R plots and custom layout styling require review. Mongo extraction stops explicitly pending a reader mapping. Check the generated README for external scripts, additional configuration and mounts.

Both test and production modes can contact real services. Never use either mode as a dry run. Supply secrets through the environment. Configure technical alert recipients in datasyncx.yaml and site recipients in CONFIG/email_list.txt. Verify site mounts and history before enabling writes.

## Generator layout

In `src/vg2c/generator/`, `build.py` orders stages and control blocks, `expressions.py` resolves values and file references, and `handlers.py` registers utility translations. Keep each function in `ops_catalog.py` independent, with local imports and explicit inputs. The package entry point uses `inspect.getsource` to include selected functions in `ops.py.j2`. The static template `query_init.py` becomes `query/__init__.py`.

## Offline verification

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q tests/test_converter.py
.\.venv\Scripts\python.exe -m ruff check src/vg2c tests/test_converter.py tests/deployment
```

Set VG2C_ICMPCS_TXT to the path of an archived ICMPCS.txt if it is absent from the checkout. The paired CWFNCO export test looks for the adjacent NGICMPCS_CWFNCO_CSR_IAM repository. Set VG2C_NATIVE_TESTS=1 to exercise export-only transcription on Windows for the paired VG2 and the user's local sqlpathfinder_vg2_examples folder. The tests compile generated modules and exercise selected paths with local temporary files, pandas, SQLite and mocked integrations.

The old translate/compiler API was removed. The companion app and its tests remain on that API pending separate migration. The converter tests and wheel check are independent of the companion.
