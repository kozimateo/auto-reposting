"""Send repost prompts to the account team on Discord and/or Telegram.

Environment:
  DISCORD_WEBHOOK_URL                 a channel webhook URL
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  a bot and the chat it posts into
"""

import os
import re

from autorepost import http


def channels() -> list[str]:
    """Which notification channels are configured."""
    found = []
    if os.environ.get("DISCORD_WEBHOOK_URL"):
        found.append("discord")
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
        found.append("telegram")
    return found


def format_pick(pick: dict, links: dict) -> str:
    """One repost prompt as plain text."""
    where = "TikTok" if pick["platform"] == "tiktok" else "Instagram"
    caption = (pick.get("caption") or "").strip().replace("\n", " ")
    if len(caption) > 120:
        caption = caption[:117] + "..."
    lines = [
        f"Repost on {where}: @{pick['clipper']} (score {pick['score']:.0f})",
        caption,
        f"1. Open the clip: {links['open']}",
        "2. "
        + (
            "Tap Share, then Repost"
            if pick["platform"] == "tiktok"
            else "Tap the Repost icon under the Reel"
        ),
        f"3. Mark done: {links['done']}",
    ]
    return "\n".join(line for line in lines if line)


def format_approval(clip: dict, approve_links: list[str]) -> str:
    """Prompt asking the team to approve a clip before it posts automatically."""
    caption = (clip.get("caption") or "").strip().replace("\n", " ")[:120]
    lines = [f"Approve to post: @{clip['clipper']} (score {clip['score']:.0f})", caption]
    lines += [f"Approve: {link}" for link in approve_links[:1]]
    lines.append("It posts at its scheduled slot once approved. Ignore it to skip.")
    return "\n".join(line for line in lines if line)


def send(text: str) -> list[str]:
    """Send a message to every configured channel; returns the channels that accepted it.

    Link previews are turned off: chat apps would otherwise fetch the links themselves.
    """
    sent = []
    hook = os.environ.get("DISCORD_WEBHOOK_URL")
    if hook:
        http.request(
            "POST",
            hook,
            json_body={
                "content": re.sub(r"(https://\S+)", r"<\1>", text)[:1900],
                "allowed_mentions": {"parse": []},
            },
        )
        sent.append("discord")
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        http.request(
            "POST",
            f"https://api.telegram.org/bot{token}/sendMessage",
            json_body={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True},
        )
        sent.append("telegram")
    return sent
