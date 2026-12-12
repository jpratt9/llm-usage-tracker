# LLM usage tracker

LLM usage in the macOS menu bar. The icon is a pie of the session window of the CLI the next pass opens on,
filled clockwise from twelve with the share used. Clicking it lists every CLI — Claude, each alias account,
Codex, then Gemini — the one passes open on ticked, each with a pie of its own and its session and weekly
windows as the share used and when they reset. With every CLI spent the pie is full. A faint ring means that
CLI's reading failed.

**Show in the menu bar**, at the foot of the menu, changes which CLI the icon is the pie of: the one the next
pass opens on, as it is by default, or any one CLI. The choice is kept in `settings.json` beside `menubar.py`.

## Where the numbers come from

It reads them itself, each CLI at most once a minute:

- **Claude** (`usage.py`): the numbers `/usage` shows, asked of the endpoint the `/usage` dialog calls with
  the OAuth token Claude Code keeps in the macOS Keychain. The token is read for the request and never kept,
  printed or logged.
- **Each alias account** (`accounts.py`): every `claude<N>` alias in `~/.zshrc` that signs in with a config
  dir of its own, read the same way off its own Keychain login.

  ```
  alias claude2='CLAUDE_CONFIG_DIR=~/.claude-2 claude'
  ```

- **Codex** (`codex_usage.py`): off the rollout files Codex writes its turns to under `~/.codex-5/sessions/`.
  Only an interactive `codex` records its limits there; `codex exec` leaves them blank.
- **Gemini** (`gemini_usage.py`): `agy -p /usage`, which answers without running a model turn.
- **Codex images** (`codex_images.py`): counted by the pipelines that draw them, as Codex reports its image
  allowance nowhere. content_machine_2.0's `common/ai_image_codex.py` adds one for every picture Codex generates
  or edits, and the menu shows the day's count against `LIMIT` (about 1,600 a day: none is published, a Plus
  account was stopped after 328 in a day, and the $100 Pro login gets five times Plus), starting again at local
  midnight. The count is kept in `~/Library/Caches/llm-usage-tracker/codex_images.json`.
- **agy images** (`agy_images.py`): counted the same way, as agy's `/usage` shows no count of pictures.
  content_machine_2.0's `common/ai_image.py` adds one for every picture agy generates or edits, and the menu shows,
  under Gemini, how many were drawn in the last five hours against `LIMIT`, each dropping off five hours after it
  was drawn. `LIMIT` is 666: none is published, a Google AI Pro login's picture costs about 3% of its 5-hour window
  (about 33 a window), and the Ultra 20x login gets twenty times Pro's. The times are kept in
  `~/Library/Caches/llm-usage-tracker/agy_images.json`.

"The CLI the next pass opens on" is the first in that order not spent past 95% of its session or weekly
window. A login whose weekly window is spent rotates on to the next login before Codex and Gemini.

The usage endpoint rate limits. A reading that fails is not asked for again for five minutes, or for as long
as the refusal's `Retry-After` says, and the last good windows keep standing in the meantime, with the reason
they aren't refreshing under them. A login's Keychain token also expires while no Claude Code runs on it; the
next Claude Code session on that login renews it.

Everything read is kept in `~/Library/Caches/llm-usage-tracker/usage.json`. Any other process that reads
usage through these modules with the same file (clear-backlog's loop does) shares the readings, so between them each CLI is still read once a minute at most, and the last
good windows outlive a restart.

## Run it

It needs PyObjC, which is in `requirements.txt`.

```
python3 -m pip install -r requirements.txt
python3 menubar.py
```

It runs as the launch agent `com.john.llm-usage-tracker`
(`~/Library/LaunchAgents/com.john.llm-usage-tracker.plist`), through a login zsh so it has the terminal's
`PATH` for `agy`. It starts at login, launchd starts it again if it ever exits, and it logs to `menubar.log`.

```
launchctl kickstart -k gui/$(id -u)/com.john.llm-usage-tracker                              # restart after changing it
launchctl bootout gui/$(id -u)/com.john.llm-usage-tracker                                   # take it out of the menu bar until next login
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.john.llm-usage-tracker.plist    # put it back
```

## Tests

```
python3 -m pytest
```
