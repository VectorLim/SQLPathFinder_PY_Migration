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

- main.py implements handle, per-site setup, the config.txt switches, workflow ordering and VF_CE logging. All three action switches default to N. The generated README lists query modules and review items.
- Simple operations stay inline. Workflows that need multi-step operations get an ops.py containing only the functions they call. The Dockerfile copies it when present.
- query/*.py contains editable SQL, DataFrame pivots and joins, and in-memory SQLite. Report, archive, copy, history and script boundaries can materialize files. Standalone query results stay in memory.
- aed.py provides gated action methods and read-only calls. function.py uses a local Docker helper in test mode. The v1.5 production image supplies config, AED, Oracle and DataSyncX.
- Unknown Windows commands are inert stubs in legacy_win.py. JMP is omitted. HTML uses pandas tables and Jinja2. Legacy R plots and custom layout styling require review. Mongo extraction stops explicitly pending a reader mapping. Check the generated README for external scripts, additional configuration and mounts.

Both test and production modes can contact real services. Never use either mode as a dry run. Supply secrets through the environment. Configure technical alert recipients in datasyncx.yaml and site recipients in CONFIG/email_list.txt. Verify site mounts and history before enabling writes.

## Generator layout

In `src/vg2c/generator/`, `build.py` orders stages and control blocks, `expressions.py` resolves values and file references, and `handlers.py` registers utility translations. Keep each function in `ops_catalog.py` independent, with local imports and explicit inputs. The package entry point uses `inspect.getsource` to copy each selected function once. The static templates `aed.py` and `query_init.py` are copied to `aed.py` and `query/__init__.py` respectively.

## Offline verification

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q tests/test_converter.py
.\.venv\Scripts\python.exe -m ruff check src/vg2c tests/test_converter.py tests/deployment
```

Set VG2C_ICMPCS_TXT to the path of an archived ICMPCS.txt if it is absent from the checkout. The paired CWFNCO export test looks for the adjacent NGICMPCS_CWFNCO_CSR_IAM repository. Set VG2C_NATIVE_TESTS=1 to exercise export-only transcription on Windows for the paired VG2 and the user's local sqlpathfinder_vg2_examples folder. The tests compile generated modules and exercise selected paths with local temporary files, pandas, SQLite and mocked integrations.

The old translate/compiler API was removed. The companion app and its tests remain on that API pending separate migration. The converter tests and wheel check are independent of the companion.
