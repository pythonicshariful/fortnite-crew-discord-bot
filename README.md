# Fortnite Crew Discord Bot

Discord bot that buys / extends **Fortnite Crew** through the Microsoft
Store using only the account's **Microsoft Store balance** — no CVV, no
card. You paste a WLID token into a Discord modal, pick the region
(Turkey or Argentina) and how many months to buy (1–10), and the bot
purchases sequentially, reporting each result, the remaining balance
and the new expiry date. All replies are ephemeral (only you see them).

The purchase flow was verified live on a Turkish test account
(2026-12-11): balance check → clone the Crew line item from the
account's own order history → create order → add item → `CheckingOut`
→ `Purchased`. The purchase **extends the subscription directly**;
cancelling the subscription first is not needed (and is not possible
with a WLID — that endpoint is trusted-partner only). Auto-renewal
stays on.

## Requirements

- Python 3.11+
- A Discord application + bot token (below)
- A Microsoft account that **already has at least one Fortnite Crew
  purchase** in its order history for the selected region, with enough
  Microsoft balance (the bot clones that purchase; see "Known limits")

## 1. Create the Discord bot

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications)
   → **New Application** → name it.
2. Open **Bot** in the left menu → **Add Bot** → **Reset Token** and
   copy the token. This is your `DISCORD_TOKEN`. Never share it.
3. No privileged intents are needed. Leave **Server Members Intent**
   and **Message Content Intent** off.
4. Open **OAuth2 → URL Generator**:
   - Scopes: `bot` and `applications.commands`
   - Bot permissions: `Send Messages` (the bot only replies to slash
     commands; no other permissions are required)
5. Open the generated URL, pick your server, and authorize.

## 2. Configure and run

```bash
cd fortnite-crew-discord-bot
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit .env
python bot.py
```

`.env` values:

| Variable | Meaning |
|---|---|
| `DISCORD_TOKEN` | Bot token from step 1 (required) |
| `DISCORD_GUILD_ID` | Optional. Your server's ID — slash commands sync to that server instantly. Leave empty for global sync (can take up to an hour). Enable Developer Mode in Discord, right-click the server → Copy Server ID. |
| `ALLOW_CONSTRUCTED_TEMPLATE` | Untested fallback, keep `false` (see "Known limits"). |

## 3. Use it

In your server, run **`/crew`** and fill in the modal:

- **WLID** — token for the Microsoft account (below)
- **Region** — `TR` (Turkey) or `AR` (Argentina)
- **Times to buy** — 1–10 months, bought one after another on the
  same account (e.g. `5` buys five months, then run `/crew` again
  with a different WLID to switch accounts)

One run at a time per Discord user. Before charging, the bot checks
the WLID is valid, the balance country matches the selected region,
and the balance covers price × times. If the balance runs out
mid-run it stops and reports how many purchases completed.

## How to get your WLID

1. Log in to the Microsoft account in your browser and open the
   Microsoft redeem page (`microsoft.com/redeem`).
2. Open DevTools (**F12**) → **Network** tab, then reload / interact
   with the page so requests appear.
3. Find the `PrepareRedeem` request → **Headers** → copy the full
   `Authorization` header value. It starts with `WLID1.0=`.

## Security notes — read this

- **A WLID is account access.** Anyone holding it can spend the
  account's Microsoft balance. Treat it like a password.
- Never post a WLID in a public channel, screenshot or video. The
  `/crew` modal and ephemeral replies keep it visible only to you,
  but whoever runs the bot process could in principle see traffic —
  only use a bot instance you trust, ideally your own.
- The bot never stores the WLID on disk and never logs it; it lives
  in memory only for the duration of one run.
- WLIDs expire. If the bot reports `401`, get a fresh WLID.

## Known limits

- **Argentina is untested.** The code derives the price and purchase
  template from the account's own Argentinian order history and
  balance currency, and errors clearly if there is no previous
  Argentinian Crew purchase — but it has not been run against a real
  Argentinian account yet.
- **First purchase must already exist.** The bot clones a previous
  Crew purchase from the account history. An account that has never
  bought Crew (in that region) gets a clear error instead of a guess.
  `ALLOW_CONSTRUCTED_TEMPLATE=true` enables an *untested* fallback
  that builds a Turkish line item from known catalogue ids
  (SKU `0005`, availability `CFQ7TTC0K52Q`, 79 TRY). It is off by
  default; enabling it is at your own risk.
- **Cancel-subscription is not performed** — it is not needed for
  this flow and not possible with a WLID. Auto-renewal remains on, so
  Microsoft may auto-charge at expiry if balance is available.
- Balance-only: if the balance does not cover the full price, the
  bot refuses rather than falling back to a card.
- The "Incorrect region" store error does not block this flow: the
  bot talks to the purchase API directly with the account's own
  market, instead of the Xbox store web page.
- **Cross-border risk check:** Microsoft can reject the final
  purchase step with `403 RiskRejected / CrossBorderPolicy` when the
  request IP country does not match the account/store region
  (observed live 2026-12-12; nothing is charged when this happens).
  Set `PROXY_URL` in `.env` to a proxy in the store region — a
  Turkish residential proxy for TR accounts — or run the bot behind
  a VPN in that region.

## Development

```
bot.py        Discord layer (slash command, modal, per-user lock)
crew_api.py   Microsoft API client (balance, orders, purchase flow)
tests/        Unit tests with mocked HTTP — no live calls
```

Run the tests:

```bash
python -m unittest discover -s tests -v
```
