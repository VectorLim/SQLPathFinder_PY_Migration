---
name: convert-to-ngicmpcs
description: Port a workflow to this repository's SOIMS v1.5 format while preserving its business rules.
argument-hint: <path to the script to convert>
---

Read the requested source without running it. Trace inputs, outputs, SQL, mail, file operations and manufacturing actions. Read README.md, main.py, dockerfile and requirements.txt first.

1. Keep handle, the concise config.txt DictReader and finally logging in main.py. Put orchestration in _handle and multi-step operations in ops.py.
2. Preserve query order and filters in query/qNN_*.py. Pass DataFrames in memory. Use the shared credentials helper, pandas and in-memory SQLite.
3. Keep site configuration, CSR, history and MMS operations in ops.py. Gate AED on both dCSR and dATTB. Test mode uses function.py with positional arguments. Preserve existing site files.
4. Isolate unported Windows tools in optional legacy_win.py. Update dockerfile COPY entries, dependencies and README review notes.
5. Verify with offline compilation and mocked tests. Both modes reach live systems. Report changes, required configuration, unresolved calls and untested behavior.
