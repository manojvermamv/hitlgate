# hitlgate

**Human-in-the-loop approvals for AI agents, scripts and CI, over Telegram.**

Ask a human to approve an action or answer a question in Telegram from Python, a shell script or CI. Run one bot or several named bots. Polling works without an inbound port. Each bot stores decisions locally in SQLite.

## Install

Use Python 3.11 or newer. In an activated virtual environment, run `python -m pip install hitlgate`. In a uv project, run `uv add hitlgate` and prefix the commands below with `uv run`. For the standalone CLI, use `uv tool install hitlgate`.

## First approval

Create a bot with [@BotFather](https://t.me/BotFather), press **Start** in its chat and have your numeric Telegram user ID ready. In a trusted directory, exclude `.env`, `.env.local` and `data/` from version control.

```sh
hitl setup
hitl doctor
hitl ask "Deploy to staging?" --timeout 5m
```

In Python, load the setup file explicitly or supply the settings through environment variables.

```python
from pathlib import Path
from hitlgate import Client, load_env_file

load_env_file(Path(".env.local"))
with Client() as client:
    decision = client.ask("Deploy to staging?", timeout=300)
    if decision.approved:
        print("Approved")
```

Only an explicit approval authorizes the action. Your application controls execution. Use one polling listener per bot. For a webhook receiver with Uvicorn, install `hitlgate[api]`.

[Documentation and examples](https://github.com/manojvermamv/hitlgate#readme) · [Issue tracker](https://github.com/manojvermamv/hitlgate/issues)

## Links

- Source and issues: https://github.com/manojvermamv/hitlgate
- Documentation: https://github.com/manojvermamv/hitlgate#readme
- Releases: https://github.com/manojvermamv/hitlgate/releases
