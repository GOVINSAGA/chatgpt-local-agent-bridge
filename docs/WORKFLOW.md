# Workflow - one change, one commit, one evolution entry

The rule for this project: **every feature addition, feature update or bug fix ends with a commit
that is pushed to GitHub, and every behaviour change gets an entry in [EVOLUTION.md](EVOLUTION.md).**
The history on GitHub and the story in `docs/` always match.

## The checklist (for every change)

1. **Make the change** in the real project (`E:\claude-llm-bridge`).
2. **Test it**: run `python -m unittest discover -s tests`, add a test for server changes; for
   panel changes also `node tests/e2e/run.cjs`; then try it for real (server tool / extension / live site, whatever the change touches).
3. **Bump the version** when behaviour changes:
   - `VERSION` in `server/bridge_server.py`
   - `"version"` in `extension/manifest.json` only when `background.js` or `manifest.json` change -
     those need the one-click reload anyway. `content.js` changes hot-swap without a reload, so the
     manifest version is left alone for them (the extension version can lag the server version).
   - patch `0.6.1` = bug fix · minor `0.7.0` = new feature
4. **Update the docs**
   - `docs/EVOLUTION.md`: add an entry at the top (*Problem → Change → Why it's better*) and a row in
     the at-a-glance table.
   - `docs/ARCHITECTURE.md`: only when the design changes (new component, endpoint, safety layer).
   - `README.md`: only when setup or usage changes.
5. **Commit and push** - one commit per feature or fix, never a mix of unrelated changes.

## Commit messages (Conventional Commits)

```
<type>: <what changed, imperative, <= 72 chars>

- bullet points: what and why
- mention user-visible effects and any safety impact
```

| type | use for |
|---|---|
| `feat` | a new feature or capability |
| `fix` | a bug fix |
| `docs` | documentation only |
| `refactor` | code change without behaviour change |
| `test` | tests only |
| `chore` | tooling, config, housekeeping |

Examples: `feat: hot-swap content.js into open tabs` · `fix: DeepSeek reply detection after UI change`

## How the push happens

**Automatic (preferred): the push mailbox.** While `start_server.bat` is running, write
`.bridge/push_request.json`:

```json
{"id": "feat-0.7.0", "message": "feat: ...\n\n- ..."}
```

The server runs `git add -A`, **refuses** if a secret is staged (`CREDENTIALS/`, `config.json`, `.env`,
`*.token`, `workspace/`), commits, pushes with the PC's Git login, and writes the result (commit hash or
error) to `.bridge/push_result.json`. This is how Claude publishes each change from a chat.

**Manual alternative** (VS Code terminal or Claude Code in VS Code):

```powershell
cd E:\claude-llm-bridge
git status        # check: no CREDENTIALS/, config.json, workspace/ entries
git add -A
git commit -m "feat: ..." -m "- ..."
git push
```

## Never commit

`CREDENTIALS/` · `server/config.json` (contains the token) · `.env` · `*.token` · `workspace/` · `.bridge/`
All are in `.gitignore`, and the push mailbox double-checks before every commit.
