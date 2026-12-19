# 0.1.2

Maintenance release. Nothing changes for you.

The bridge app now takes one more optional part, `muse_choices`. A maintainer
setup can use it to show suggested-reply buttons in the Slack direct message.
Pressing a button sends that text to the bridge as if you typed it. The public
package does not ship that part, and it is off by default. Without it, the
bridge works exactly as in 0.1.1.

The saved watch queue now keeps those suggested replies when a post is retried.
Nothing is stored for them in the public package.

Upgrade with `pipx upgrade claude-slack-bridge` (or
`pip install -U claude-slack-bridge`), then restart `claude-slack-bridge start`.
No setting or Slack app change is needed.
