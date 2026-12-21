# Obsidian vault tools

Keeps a vault clean and safe to sync across devices. Standard-library Python 3.8+ and bash. No installs needed.

## vault_tidy.py

```bash
python3 vault_tidy.py ~/Documents/"Dylan Brain"            # dry run, writes _vault_health.md
python3 vault_tidy.py ~/Documents/"Dylan Brain" --apply    # make the changes
python3 vault_tidy.py ~/Documents/"Dylan Brain" --undo     # put the last --apply back
```

**Fixes automatically**
- Root notes that are byte-identical copies of a note in a subfolder go to `.trash/`
- Sync conflict copies (Syncthing, Dropbox, iCloud "Note 2") identical to the original go to `.trash/`
- Empty notes that nothing links to go to `.trash/`
- `Untitled N` notes get renamed from their `title:` property or first line. Links follow.
- Names that break sync on Windows, iOS or Android, or break Obsidian links (`: * ? " < > | # ^ [ ]`, trailing dots) get renamed. Links follow.
- `![](pic.png)` style links whose file moved get repointed
- `[[Old/Folder/Note]]` links whose note moved become `[[Note]]`
- Code blocks and inline code are never touched

**Reports only** (in `_vault_health.md`): same-name notes with different content, case-only clashes, conflicts that need a human merge, git conflict markers, the top unresolved link targets, orphan attachments, and files over 5 MB.

Every `--apply` saves the original of each edited note and a move log in `.vault_tidy/<timestamp>/`, so `--undo` is exact. Run it twice in a row and the second run finds nothing to do.

## Syncing

Choose one method. Running two at once (for example Obsidian Sync plus git) is the main way conflict copies get created.

**Obsidian Sync** (paid, easiest, works on phone): Settings → Sync. Keep files under 5 MB on the Standard plan. The tidy report lists any larger ones.

**Git (free)**, using a **private** repo, never this public one:
1. Copy `vault.gitignore` into the vault as `.gitignore`.
2. One time, run `git init -b main && git remote add origin <private repo url>`, then commit and push.
3. Desktop: install the **Obsidian Git** community plugin and set auto commit-and-sync to 10 minutes. Or run `vault-sync.sh` on a timer:

```bash
crontab -e
# */10 * * * * /path/to/vault-sync.sh "/home/you/Documents/Dylan Brain" >> ~/.vault-sync.log 2>&1
```

`vault-sync.sh` commits, pulls with rebase and pushes. On a conflict it backs out and pushes nothing.

## Tests

```bash
python3 -m unittest test_vault_tidy -v
```
