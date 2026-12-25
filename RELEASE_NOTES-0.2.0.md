# 0.2.0

This is the last feature update for this bridge. New features go into the
[unified edition](https://github.com/ssamssae/unified-bridge). This bridge keeps
working as it is.

이 브릿지의 마지막 기능 업데이트입니다. 앞으로의 새 기능은 통합판에 들어갑니다.

## Fixed

- **Answers now come back to Slack.** In 0.1.0 to 0.1.3, Claude Code received your
  message but its answer never reached Slack on most computers. The bridge looked
  for a mark that only our own computers add. It now finds your message by its
  text. We are sorry. Please upgrade and restart the bridge.
- **Long messages are answered once.** A message with several lines came back to
  you as terminal input, and its answer was posted twice.
- **Question buttons work.** They were off, and they only came up after the question
  was answered. Run `claude-slack-bridge setup` once more to add the hook they need.
- **Signs arrive as you type them.** `a && b < c` reached Claude Code as
  `a &amp;&amp; b &lt; c`.
- **No silent waits.** The bridge now tells you when Claude Code asks for permission,
  when an answer cannot be found, and when there is no Claude Code window.
- **English.** Notices and question cards are in English unless your computer is set
  to Korean.

0.1.0 부터 0.1.3 까지는 대부분의 컴퓨터에서 Claude Code 의 답이 슬랙에 오지 않았습니다.
우리 컴퓨터에만 있는 표시를 찾았기 때문입니다. 이제 보낸 글로 찾습니다. 불편을 드려
죄송합니다. 업데이트한 뒤 브릿지를 다시 켜 주세요. 질문 단추도 이제 질문이
떠 있는 동안 뜹니다. `claude-slack-bridge setup` 을 한 번 더 해 주세요.

- **Nothing is approved for you.** This version needs claude-telegram-bridge 0.14.29,
  which stops approving Claude Code permission prompts by itself.

## New

- **Working status.** While Claude Code prepares an answer, Slack shows under your
  message that the app is working. It goes away when the answer arrives, and it is
  hidden while Claude Code waits for you to answer a question. If the status call
  fails, the answer still comes. Start with `SLACK_BRIDGE_TYPING=0` to turn it off.
- **Photos, files, and voice.** Upload them to the direct message, up to 20MB each.
  The bridge saves them on your computer and gives Claude Code the path. Voice needs
  a transcription tool on your computer, such as whisper-cli. Before this version,
  a message with a file was dropped without a word.
- `claude-slack-bridge doctor` checks the permission to read files.

## Upgrade

1. `pipx upgrade claude-slack-bridge` (or `pip install -U claude-slack-bridge`)
2. To receive files, open https://api.slack.com/apps, choose your app, go to OAuth &
   Permissions, add `files:read` under Bot Token Scopes, and press Reinstall to on
   the same page. The tokens stay the same. Skip this step if you only send text.
3. `claude-slack-bridge setup`, and press Enter at each question to keep the saved
   value. This adds the hook for question buttons.
4. Restart Claude Code, then `claude-slack-bridge start`.
