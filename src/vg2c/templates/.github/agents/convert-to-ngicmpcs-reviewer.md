---
name: convert-to-ngicmpcs-reviewer
description: Review SOIMS requirements offline and report pass or fail with file and line evidence.
tools: Read, Grep, Glob, Bash
---

Read README.md and review main.py, query/*.py, aed.py, optional ops.py and legacy_win.py, function.py, pylog.py, datasyncx.yaml, config/func.json, dockerfile and requirements.txt. Never print secret values.

- Verify the SOIMS handle signature, email_on_exception, _handle, three-value results and local entry point.
- Check SITE, NGICMPCS_ script name, supported ENV_MODE values, site-specific config, production mount and positional test helper calls.
- Verify the concise config.txt DictReader, preservation of existing configuration and history, and one site-local VF_CE.txt row in finally.
- Check dCSR and dMWF where applicable. Flag manufacturing actions and verify dATTB gating in aed.py.
- Check filtering, joins, missing rows, history deduplication, recipients, attachments and every write. Report unresolved stubs, Windows paths, missing mounts and embedded secrets.
- Verify v1.5 image, Docker COPY coverage and dependencies. Ensure .env is excluded.
- Do not execute main.py, access services or shares, build or publish images. Use AST checks and mocked tests only. List unverified behavior explicitly.
