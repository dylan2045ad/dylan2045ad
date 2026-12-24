---
name: verify
description: Check a change in this repo from start to finish before calling it done. Use before every pull request or "done" message.
---

# Verify

1. Restate the ask in one line.
2. Changed `obsidian-vault-tools/`? Run `python3 -m unittest discover -s obsidian-vault-tools -v`. Then run `vault_tidy.py` on a throwaway sample folder: dry run, `--apply`, `--undo`. After the undo every note must match the original; only `_vault_health.md`, `.vault_tidy/` and `.trash/` may remain. Never test on a real vault.
3. Changed `README.md`? Open every link you added or edited. List links this session's network blocked as "not checked".
4. Match every number, date and name to its source.
5. Read `git diff` for private details. This repo is public.
6. Report: `Checked: <what you ran or opened> | Result: <pass or what failed> | Not checked: <anything left>`
