# 0.1.3

Link previews are now off in every message the bridge sends. Slack no
longer opens a link in an answer on its own. Links still work.

Why: Slack opens the links in a message to build the preview, even if nobody
clicks. If a page or file the AI reads hides an instruction, it could make the
AI put a secret into a link in its answer, and that request alone could leak it.

Every new message, with or without buttons, now goes out with `unfurl_links` and
`unfurl_media` set to false. The preview under a message is gone. Slack has no
such option for editing a message, so edits are unchanged.

Upgrade with `pipx upgrade claude-slack-bridge` (or
`pip install -U claude-slack-bridge`), then restart `claude-slack-bridge start`.
No setting or Slack app change is needed.
