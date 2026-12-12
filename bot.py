"""Discord layer for the Fortnite Crew purchase bot.

Slash command /crew opens a modal (WLID, region, times). All replies
are ephemeral, the WLID is never stored or logged, purchases for one
Discord user run sequentially behind a per-user lock, and the blocking
Microsoft API calls run in a worker thread.
"""

from __future__ import annotations

import asyncio
import logging
import os

import discord
from discord import app_commands
from dotenv import load_dotenv

from crew_api import (
    CrewApiError,
    MicrosoftCrewClient,
    PurchaseResult,
    mask_wlid,
    parse_region,
    parse_times,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("crew_bot")

load_dotenv()

ALLOW_CONSTRUCTED_TEMPLATE = os.getenv(
    "ALLOW_CONSTRUCTED_TEMPLATE", "false"
).strip().lower() in {"1", "true", "yes"}

# Optional proxy for Microsoft API calls, e.g.
# http://user:pass@host:port — use one in the store region
# (Turkey for TR accounts) to avoid Microsoft's cross-border
# risk check rejecting the purchase.
PROXY_URL = os.getenv("PROXY_URL", "").strip() or None

# One run at a time per Discord user (one account at a time).
_user_locks: dict[int, asyncio.Lock] = {}


def _lock_for(user_id: int) -> asyncio.Lock:
    lock = _user_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[user_id] = lock
    return lock


def _format_result(result: PurchaseResult, total: int) -> str:
    lines = [
        f"✅ Purchase {result.index}/{total} done — "
        f"charged {result.charged:.2f} {result.currency}"
        + (f", order {result.short_order_id}" if result.short_order_id else "")
    ]
    if result.balance_after is not None:
        lines.append(
            f"Remaining balance: {result.balance_after:.2f} {result.currency}"
        )
    if result.expiry:
        lines.append(f"Crew expiry now: {result.expiry}")
    return "\n".join(lines)


class CrewModal(discord.ui.Modal, title="Buy Fortnite Crew"):
    wlid = discord.ui.TextInput(
        label="WLID",
        style=discord.TextStyle.paragraph,
        placeholder="Paste the WLID token for this account",
        required=True,
        max_length=4000,
    )
    region = discord.ui.TextInput(
        label="Region (TR or AR)",
        placeholder="TR",
        default="TR",
        required=True,
        max_length=20,
    )
    times = discord.ui.TextInput(
        label="Times to buy (1-10)",
        placeholder="1",
        default="1",
        required=True,
        max_length=2,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        wlid = self.wlid.value.strip()
        try:
            region = parse_region(self.region.value)
            times = parse_times(self.times.value)
            if not wlid:
                raise CrewApiError("WLID is empty.")
        except CrewApiError as exc:
            await interaction.response.send_message(
                f"⚠️ {exc}", ephemeral=True
            )
            return

        lock = _lock_for(interaction.user.id)
        if lock.locked():
            await interaction.response.send_message(
                "⏳ A purchase run is already in progress for you. "
                "Wait for it to finish before starting another.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        async with lock:
            logger.info(
                "Crew run started user=%s region=%s times=%s wlid=%s",
                interaction.user.id, region.code, times, mask_wlid(wlid),
            )
            client = MicrosoftCrewClient(
                wlid,
                allow_constructed_template=ALLOW_CONSTRUCTED_TEMPLATE,
                proxy_url=PROXY_URL,
            )
            loop = asyncio.get_running_loop()
            progress: asyncio.Queue[str] = asyncio.Queue()

            def on_result(result: PurchaseResult) -> None:
                loop.call_soon_threadsafe(
                    progress.put_nowait, _format_result(result, times)
                )

            async def drain_progress() -> None:
                while True:
                    message = await progress.get()
                    await interaction.followup.send(message, ephemeral=True)

            drainer = asyncio.create_task(drain_progress())
            try:
                report = await asyncio.to_thread(
                    client.buy_multiple, region, times, on_result
                )
            except CrewApiError as exc:
                await interaction.followup.send(
                    f"❌ {exc}", ephemeral=True
                )
                return
            except Exception:  # never leak stack traces to Discord
                logger.exception("Unexpected error during Crew run")
                await interaction.followup.send(
                    "❌ Unexpected error. Nothing was confirmed — check "
                    "the account balance/subscription before retrying.",
                    ephemeral=True,
                )
                return
            finally:
                # Let queued progress messages flush, then stop draining.
                await asyncio.sleep(0.1)
                drainer.cancel()

            done = len(report.results)
            summary = f"Finished: {done}/{times} purchase(s) completed."
            if report.stopped_reason:
                summary += f"\nStopped early: {report.stopped_reason}"
            await interaction.followup.send(summary, ephemeral=True)


class CrewBot(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()  # no privileged intents needed
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self) -> None:
        guild_id = os.getenv("DISCORD_GUILD_ID", "").strip()
        if guild_id:
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            logger.info("Slash commands synced to guild %s", guild_id)
        else:
            await self.tree.sync()
            logger.info("Slash commands synced globally")


bot = CrewBot()


@bot.tree.command(
    name="crew",
    description="Buy/extend Fortnite Crew with Microsoft balance (WLID)",
)
async def crew_command(interaction: discord.Interaction) -> None:
    await interaction.response.send_modal(CrewModal())


def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "DISCORD_TOKEN is not set. Copy .env.example to .env and "
            "fill in the bot token."
        )
    bot.run(token)


if __name__ == "__main__":
    main()
