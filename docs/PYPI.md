# hitlgate

**Human-in-the-loop approvals for AI agents, scripts and CI, over Telegram or Slack.**

Ask a human to approve an action or answer a question in Telegram or Slack from Python, a shell script or CI. Preview videos, images and documents before you approve. No inbound port is needed, and decisions are stored locally in SQLite.

## Install

Use Python 3.11 or newer. In an activated virtual environment, run `python -m pip install hitlgate`. In a uv project, run `uv add hitlgate` and prefix the commands below with `uv run`. For the standalone CLI, use `uv tool install hitlgate`. For Slack, install `"hitlgate[slack]"` and run `hitl setup --channel slack`.

## First approval

Step-by-step guides: [Telegram](https://github.com/manojvermamv/hitlgate/blob/main/docs/TELEGRAM.md) · [Slack](https://github.com/manojvermamv/hitlgate/blob/main/docs/SLACK.md)

For Telegram in short: create a bot with [@BotFather](https://t.me/BotFather), press **Start** in its chat and have your numeric Telegram user ID ready. In a trusted directory, exclude `.env`, `.env.local` and `data/` from version control.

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

Only an explicit approval authorizes the action. Your application controls execution. Use one listener per Telegram bot or Slack app. For a Telegram webhook receiver with Uvicorn, install `hitlgate[api]`.

[Documentation and examples](https://github.com/manojvermamv/hitlgate#readme) · [Issue tracker](https://github.com/manojvermamv/hitlgate/issues)

## Links

- Source and issues: https://github.com/manojvermamv/hitlgate
- Documentation: https://github.com/manojvermamv/hitlgate#readme
- Releases: https://github.com/manojvermamv/hitlgate/releases
