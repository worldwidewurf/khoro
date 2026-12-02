---
paths:
  - "__never_matches__/**"
---

<!-- Project-specific gotchas live here, one topic per file, scoped with paths: so they load only
     when Claude touches matching files. Example (save as e.g. database.md):

---
paths:
  - "src/db/**/*.py"
  - "migrations/**"
---
# Database gotchas
- Always pass `timeout=` to the pool; default is infinite and exhausts connections under load.
-->
