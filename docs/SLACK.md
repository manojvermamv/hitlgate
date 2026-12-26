# Set up Slack

Get approval requests in Slack, with buttons to approve or deny. You need Python 3.11 or newer, hitlgate 0.4.0 or newer, and a Slack workspace where you can add apps. You don't need a server or a public URL.

## 1. Install

```sh
python -m pip install "hitlgate[slack]"
```

## 2. Create the Slack app

In your project folder, run:

```sh
hitl setup --channel slack
```

It prints a link, then waits for your tokens. Leave it waiting and open the link:

1. Choose your workspace, then select **Next** and **Create**.
2. Open **Install App** and select **Install to** your workspace, then **Allow**. An admin may need to approve it.

The app can post messages, upload files and open direct messages. It can't read your conversations.

## 3. Copy three values

| Value | Starts with | Where to find it |
|---|---|---|
| Bot token | `xoxb-` | **OAuth & Permissions** → Bot User OAuth Token |
| App token | `xapp-` | **Basic Information** → App-Level Tokens → **Generate Token and Scopes** → add `connections:write` → **Generate** |
| Your member ID | `U` | Your Slack profile → three dots → **Copy member ID** |

Treat both tokens like passwords. Use the member ID of the account that will approve. Only the IDs you list can.

## 4. Finish setup

Go back to the terminal and paste each value when asked. Tokens stay hidden as you paste. A blank channel ID sends a DM to the lowest member ID in alphabetical order. To choose a specific recipient, enter their member ID.

Type `y` to save. You should see **polling checks passed**.

Your settings are saved in `.env.local`. Add `.env.local` and `data/` to `.gitignore`.

## 5. Try it

```sh
hitl ask "Deploy to staging?" --timeout 5m
```

In Slack, open **hitlgate** under **Apps** and choose **Approve**. The command finishes with `resolved: approve`.

## Everyday use

```sh
hitl ask "Publish this video?" --file final.mp4   # preview files first, up to 100 MB each
hitl ask "Which version?" --text                  # type an answer in the message's text box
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

## Use a channel

1. In the channel, type `/invite @hitlgate`.
2. Open the channel's details and copy the **Channel ID** at the bottom. It starts with `C`.
3. Use it once with `--chat`, or enter it in `hitl setup --channel slack` to make it the default.

```sh
hitl ask "Deploy to production?" --chat C012AB3CD
```

Everyone in the channel can see requests and files. Only your approvers can answer them.

## Fix common problems

Run `hitl doctor` first. It checks your setup without posting anything.

| Problem | Fix |
|---|---|
| `not_in_channel` | Type `/invite @hitlgate` in the channel |
| `invalid_auth` | Copy both tokens again. `xoxb-` is the bot token, `xapp-` is the app token |
| `missing_scope` | Update the app to match `hitl slack manifest`, then reinstall it |
| No request appears | Check that the member ID belongs to the account you're signed in with |
| "You are not allowed to answer this" | Add that person's member ID to the approvers with `hitl setup --channel slack` |
| "Another listener uses this Slack app" | Stop the other hitlgate program, or [share one listener](OPERATIONS.md) |
| "Database belongs to another bot or Slack token" | Set `HITL_DB` to a new file for Slack |

## Good to know

- Use a separate `HITL_DB` for each bot token. After replacing an `xoxb-` token or upgrading from a pre-release Slack database, keep the old database for history and choose a fresh path. Run `hitl doctor` again.
- Buttons work only while hitlgate is running. If Slack shows an error, start it and tap again.
- Slack connects without webhooks. Named bots (`hitl bot`) and the serverless adapters are for Telegram only.
- File names and contents go to Slack unmasked. Open the preview before approving. Files can remain after a failed request or a decision.

[Use Telegram instead](TELEGRAM.md)
