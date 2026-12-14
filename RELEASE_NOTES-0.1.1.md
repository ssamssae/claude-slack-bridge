# 0.1.1

Maintenance release. Nothing changes for you.

The bridge app now takes one more optional part, `scheduled_cards`. A
maintainer setup can use it to show extra approval cards in the Slack direct
message. The public package does not ship that part, and it is off by default.
Without it, the bridge works exactly as in 0.1.0.

Upgrade with `pipx upgrade claude-slack-bridge` (or
`pip install -U claude-slack-bridge`), then restart `claude-slack-bridge start`.
No setting or Slack app change is needed.
