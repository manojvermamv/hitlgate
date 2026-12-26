# Set up Telegram

Get approval requests in Telegram, with buttons to approve or deny. You need Python 3.11 or newer and a Telegram account. You don't need a server or a public URL.

## 1. Install

```sh
python -m pip install hitlgate
```

## 2. Create a bot

1. In Telegram, open [@BotFather](https://t.me/BotFather) and send `/newbot`.
2. Choose a name and a username. BotFather replies with a **token**, like `123456789:AAH...`.
3. Open your new bot's chat and press **Start**. Without this, the bot can't message you.

Treat the token like a password.

## 3. Find your Telegram ID

Open [@userinfobot](https://t.me/userinfobot) and press **Start**. It replies with your ID, a number like `862970000`. Only the IDs you list can approve.

## 4. Connect hitlgate

In your project folder, run:

```sh
hitl setup
```

| It asks for | Enter |
|---|---|
| Bot token | The whole token, including the number before the colon. Nothing shows as you paste |
| Approver user IDs | Your ID. Separate several with commas |
| Chat ID | Leave blank for a private chat with the lowest listed user ID |

Type `y` to save. You should see **polling checks passed**.

Your settings are saved in `.env.local`. Add `.env.local` and `data/` to `.gitignore`.

## 5. Try it

```sh
hitl ask "Deploy to staging?" --timeout 5m
```

Tap **Approve** in Telegram, and the command finishes with `resolved: approve`.

## Everyday use

```sh
hitl ask "Publish this video?" --file final.mp4   # preview files first, up to 50 MB each
hitl ask "Which version?" --text                  # type an answer: reply to the bot's message
```

In a script, continue only if approval succeeded:

```sh
hitl ask "Deploy to production?" --timeout 10m && ./deploy.sh
```

In Python:

```python
from pathlib import Path
from hitlgate import Client, load_env_file

load_env_file(Path(".env.local"))
with Client() as hitl:
    if hitl.ask("Deploy to production?", timeout=600).approved:
        print("Approved")
```

## Use a group

1. Add the bot to the group.
2. Open the group in [Telegram Web](https://web.telegram.org/a/). The group ID is the number after `#` in the address, including the minus sign.
3. Run `hitl setup` again and enter it as the chat ID.

Everyone in the group can see requests. Only your approvers can answer them.

## Fix common problems

Run `hitl doctor` first. It checks your setup without sending anything.

| Problem | Fix |
|---|---|
| "does not look like a bot token" | Paste the whole token again, including the number and colon |
| Chat check fails | Press **Start** in the bot's chat, or add the bot to the group |
| "Telegram polling conflict" | Another program is using this bot. Stop it, or create a second bot |
| "Webhook active" | Run `hitl telegram mode polling`, if nothing else uses the bot |
| "Database belongs to a different Telegram bot" | Set `HITL_DB` to a new file for the new bot |
| "You are not allowed to answer this" | Add that person's ID to the approvers with `hitl setup` |

## Next steps

- [Several jobs or several bots](OPERATIONS.md)
- [Webhooks and serverless](SERVERLESS.md)
- [Use Slack instead](SLACK.md)
