# garmin-mcp

Your own local MCP server: Claude reads your Garmin Connect data, live and read-only.

```
Claude Desktop ──stdio──> garmin-mcp (your Mac) ──https──> Garmin Personal API
```

Claude Desktop starts and stops the server itself. The server opens no port and writes nothing to Garmin.

## Install (macOS)

1. **Get the code** in your home folder. macOS restricts app access to Documents, Desktop and Downloads, so avoid those.

   ```bash
   git clone https://github.com/emmqnuel/garmin-mcp.git ~/garmin-mcp
   cd ~/garmin-mcp
   ```

2. **Install [uv](https://docs.astral.sh/uv/)**, which manages Python and the dependencies:

   ```bash
   brew install uv
   ```

3. **Install the server**, with the exact versions from `uv.lock`:

   ```bash
   uv sync --frozen --no-dev
   ```

   To change the code, leave out `--no-dev`: it skips the test tools.

4. **Create your key** at <https://connect.garmin.com/app/settings/personalApiToken> (1 year at most, shown only once), then save it:

   ```bash
   .venv/bin/garmin-mcp setup
   ```

   The key is tested, then written to `~/.config/garmin/connect-personal-api-key`, readable by your user only.

5. **Check each type of data:**

   ```bash
   .venv/bin/garmin-mcp check
   ```

   The output has no personal values, so you can show it to Claude if a line says `FAILED` or `empty`.

6. **Connect Claude Desktop:**

   ```bash
   .venv/bin/garmin-mcp config
   ```

   In Claude Desktop: Settings → Developer → Edit Config. Add the block it printed. Keep any keys already in the file. If `mcpServers` already exists, add only `garmin` inside it.

7. **Quit Claude Desktop with Cmd + Q**, start it again, then ask: "List my last 5 Garmin activities."

If you move the folder, repeat steps 3 and 6: the configuration holds an absolute path.

## Tools

| Tool | Data |
|---|---|
| `list_activities` | Activities: pace, HR, zones, load, VO2 max of the session |
| `get_activity` | Details of one activity |
| `training_volume` | Volume per week or month, up to 4 years per call |
| `get_sleep` | Sleep: duration, phases, score, bedtime and wake time |
| `get_hrv` | Overnight HRV, balanced range, status |
| `get_body_battery` | Charged, drained, highest, lowest |
| `get_daily_summary` | Resting HR, stress, Body Battery, steps |
| `get_vo2max` | Daily VO2 max |
| `get_weight` | Weight and body composition |
| `get_heart_rate_zones` | HR zones |
| `garmin_get` | Any other Personal API endpoint, read-only |

The health tools that cover a period accept `group` = `day`, `week` or `month`, and 400 days per call.

There are no race predictions or personal records: Garmin's official client has no endpoint for them. There are no laps yet: they are planned for v2, from the FIT files.

## Privacy

- The key is sent only to Garmin, over HTTPS.
- Your name, device ids and GPS coordinates are removed from the answers. Activity names stay, and can contain a town.
- Claude reads the rest, so it goes to Anthropic like anything in a chat.
- No training data is stored on disk. Only the key and a 24-hour token are, in `~/.config/garmin`.

## Maintenance

| Situation | Action |
|---|---|
| The key expired | Create a new key, then run `.venv/bin/garmin-mcp setup`. No need to restart Claude |
| Some data stopped coming through | Run `.venv/bin/garmin-mcp check` and show the output to Claude |
| Update the dependencies | `uv lock --upgrade && uv sync && uv run pytest` |
| Update Garmin's client | Change its version in `pyproject.toml`, then run the line above |
| Uninstall | Remove `garmin` from the configuration, delete the key at Garmin, then delete `~/garmin-mcp` and `~/.config/garmin` |

Claude Desktop log: `~/Library/Logs/Claude/mcp-server-garmin.log`.

## The code

- `garmin_data.py`: calls to Garmin, rate limit, splitting of periods, tables.
- `garmin_mcp.py`: the MCP tools and the commands.
- `tests/`: the real server, started as Claude starts it, against a fake Garmin.

Authentication and URLs come from [Garmin's official client](https://github.com/garmin/connect-personal-api-python) (Apache 2.0).

The shape of some Garmin answers is not clearly documented. When an answer is not recognised, the tool says so and shows its structure instead of returning an unexplained empty table.
