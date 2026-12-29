After each refactor, check affected callers, imports, helpers, files, tests and documentation. Remove leftovers introduced or made redundant by the change. Verify remaining behavior with focused offline tests, including validation and failure paths.

Keep handle and the concise config.txt CSV reader in main.py. Put DataFrame stages in query/*.py and all AED access in aed.py. Review ops.py and legacy_win.py when present. Both environment modes can reach production systems. Use mocked services and temporary local paths for verification.
