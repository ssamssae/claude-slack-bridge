# claude-slack-bridge

> **New: a unified edition.** [Unified Bridge](https://github.com/ssamssae/unified-bridge) connects Telegram, Slack and Discord to several AI tools in one program. This bridge keeps working as it is.
>
> **0.2.0 is the last feature update for this bridge. New features go into the unified edition.**

A Slack direct message is typed into the Claude Code window on this computer.
Claude Code's answer comes back to that direct message.
When Claude Code asks a question, Slack shows buttons for the choices.
Photos, files, and voice you upload to that direct message reach Claude Code too.

한국어 설명은 [README.ko.md](README.ko.md)에 있습니다.

## What you need

- macOS or Linux. On Windows, use WSL.
- Python 3.10 or newer
- tmux
- Claude Code
- Permission to create an app in your Slack workspace

## Five steps

1. Create the Slack app. Choose Create New App, then From a manifest, and paste `slack-app-manifest.yaml` from this repository. The manifest asks only for direct messages, sending messages, emoji reactions, and reading the files you upload.
2. Create an app-level token. Under Basic Information, App-Level Tokens, add the `connections:write` scope. That token starts with `xapp-`. The bot token starts with `xoxb-` after you install the app to the workspace.
3. Install.

```bash
pipx install claude-slack-bridge
```

4. Save the local config.

```bash
claude-slack-bridge setup
```

The bot token and the app token are hidden while you type. In Slack, open your profile, click the three dots, and choose Copy member ID. Your user ID starts with `U`.

5. Open two tmux windows. Start Claude Code in one. Start the bridge in the other.

```bash
tmux new -s claude
claude
```

```bash
claude-slack-bridge start
```

The bridge prints one line when it is running. Send the app a direct message in Slack.

Reactions on your message: 👀 received, ⏳ waiting for the work before it, ✅ answered, ⚠️ not answered. On ⚠️ the bridge usually tells you why.

## What changed in 0.2.0

- **Working status:** while Claude Code prepares an answer, Slack shows under your message that the app is working. It goes away when the answer arrives. It is hidden while Claude Code waits for you to answer a question.
- **Photos, files, and voice:** upload them to the direct message. The bridge saves them on this computer and gives Claude Code the path.
- `doctor` checks the permission to read files.

If you are upgrading from 0.1, add one permission to your Slack app. Open <https://api.slack.com/apps>, choose your app, go to OAuth & Permissions, add `files:read` under Bot Token Scopes, and press Reinstall to on the same page. Text and the working status work without it.

Then run `claude-slack-bridge setup` once more, and restart Claude Code and the bridge. Press Enter at each question to keep the saved value. This adds a Claude Code hook that shows question buttons while the question is still open.

## Photos, files, and voice

Each file can be up to 20MB, and one message can hold several. If any of them cannot be received, the message is not passed on and the bridge tells you why.
Files are saved in `~/.config/claude-slack-bridge/state/files`, readable only by you. The bridge does not delete them, so remove the ones you no longer need.
Voice is passed on as a sound file. Claude Code needs a transcription tool on this computer, such as whisper-cli, to understand it.
If Claude Code asks whether it may read a file or run a tool, the bridge tells you in Slack. Answer in the terminal. That prompt has no Slack buttons.
Only files uploaded to Slack work. Download files kept elsewhere, such as Google Drive, and upload them.

## Turn the working status off

```bash
SLACK_BRIDGE_TYPING=0 claude-slack-bridge start
```

## Question buttons

When Claude Code shows a numbered question, the bridge posts those choices as Slack buttons.
Press a button and the bridge types that number into the Claude Code window.
If the question on screen has changed, the button does not type.
Questions that allow many selections, or a free-text line, have no button. Answer those in the terminal.
To turn the buttons off, create an empty file `~/.claude/state/slack-approval-buttons.off`. Delete the file to turn them on again.

## Also show what you type in the terminal

This part is optional. Send the bot one direct message and that room is remembered. Text you type in the terminal is then copied into that direct message.
To turn that off, create an empty file `~/.claude/state/slack-mirror.off`. Delete the file to turn it on again.

## Use it with the Telegram bridge

You can run the Telegram bridge against the same `claude` tmux session. The two bridges take turns typing into that one window.

## When you are stuck

`claude-slack-bridge doctor` prints one ✅ or ❌ line per check. The ❌ lines are below.

| Line you see | Same line |
| --- | --- |
| ❌ Config file is missing. Fix: claude-slack-bridge setup | ❌ Config file is missing. Fix: claude-slack-bridge setup |
| ❌ The config directory must be mode 0700, and the config and token files must be mode 0600. Fix: chmod 700 ~/.config/claude-slack-bridge && chmod 600 ~/.config/claude-slack-bridge/config.json ~/.config/claude-slack-bridge/tokens.json | ❌ The config directory must be mode 0700, and the config and token files must be mode 0600. Fix: chmod 700 ~/.config/claude-slack-bridge && chmod 600 ~/.config/claude-slack-bridge/config.json ~/.config/claude-slack-bridge/tokens.json |
| ❌ Token shape is wrong. Fix: claude-slack-bridge setup | ❌ Token shape is wrong. Fix: claude-slack-bridge setup |
| ❌ Slack auth.test failed. Fix: claude-slack-bridge setup | ❌ Slack auth.test failed. Fix: claude-slack-bridge setup |
| ❌ The Slack app has no files:read scope, so photos, files, and voice cannot be received. Text still works. Fix: open api.slack.com/apps → your app → OAuth & Permissions → Bot Token Scopes, add files:read, and press Reinstall to on the same page | ❌ The Slack app has no files:read scope, so photos, files, and voice cannot be received. Text still works. Fix: open api.slack.com/apps → your app → OAuth & Permissions → Bot Token Scopes, add files:read, and press Reinstall to on the same page |
| ❌ Could not open a Socket Mode connection. Fix: create an app token with connections:write and run claude-slack-bridge setup | ❌ Could not open a Socket Mode connection. Fix: create an app token with connections:write and run claude-slack-bridge setup |
| ❌ tmux is not installed. Fix: install tmux | ❌ tmux is not installed. Fix: install tmux |
| ❌ tmux session claude is missing. Fix: tmux new -s claude | ❌ tmux session claude is missing. Fix: tmux new -s claude |
| ❌ That window is not a Claude Code screen. Fix: run claude inside that session | ❌ That window is not a Claude Code screen. Fix: run claude inside that session |
| ❌ The Claude Code hooks (session and question) are not registered. Fix: claude-slack-bridge setup | ❌ The Claude Code hooks (session and question) are not registered. Fix: claude-slack-bridge setup |
| ❌ The session file was not updated in the last 24 hours. Fix: start claude again inside the tmux session | ❌ The session file was not updated in the last 24 hours. Fix: start claude again inside the tmux session |
| ❌ claude-telegram-bridge is older than 0.14.29. Fix: pip install 'claude-telegram-bridge>=0.14.29' | ❌ claude-telegram-bridge is older than 0.14.29. Fix: pip install 'claude-telegram-bridge>=0.14.29' |
| ❌ slack_sdk is older than 3.51 or missing. Fix: pip install 'slack_sdk>=3.51,<4' | ❌ slack_sdk is older than 3.51 or missing. Fix: pip install 'slack_sdk>=3.51,<4' |

A Korean system locale uses Korean. Anything else uses English. `doctor --lang ko` or `doctor --lang en` overrides the locale.

## Security

The token file is mode 0600. The config directory is mode 0700.
Only the Slack users you allowed can drive the bridge.
An empty allow list makes start refuse to run.
The bridge does not print tokens or the socket address.

## Remove it

```bash
pipx uninstall claude-slack-bridge
rm -rf ~/.config/claude-slack-bridge
```

The two Claude Code hooks (`claude-telegram-bridge-session-start.sh` and `claude-askq-sidecar.sh`) are shared with the Telegram bridge. Leave them in place if you still use that bridge.
If you do not, delete only those two entries from `~/.claude/settings.json`.
If setup changed that file, a backup sits in the same folder.

## License

MIT. Copyright 2026 Kang Daejong. See [LICENSE](LICENSE).
