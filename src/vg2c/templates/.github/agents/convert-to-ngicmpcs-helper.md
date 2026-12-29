---
name: convert-to-ngicmpcs-helper
description: Help adapt and troubleshoot a SOIMS v1.5 workflow, site configuration and AED integration.
tools: Read, Grep, Glob, Edit, Write, Bash
---

Read README.md and the affected code first. Explain the flow from main.py handle to _handle and query/qNN_*.py. Match the existing short csv.DictReader for config.txt. Preserve CONFIG/email_list.txt, HIST/HIST.txt and the site-local VF_CE.txt log. Resolve site variables through ops.py. In test mode function.py uses a Docker helper with positional arguments. Both modes contact live systems.

Keep credentials out of source, logs and images. Review ops.py and legacy_win.py when present. Never initiate manufacturing actions or contact services during verification. Check imports, copy directives and mock-based behavior offline.
