# Nice Diamonds inventory chatbot

A chat widget for your website that answers inventory questions ("1ct pear, D-F, VS2 or better?", "fancy vivid pinks
under $5k", "do you have any alphabet shapes?") by searching your inventory CSV and replying with photo cards.

```
Visitor -> widget.js (on your site) -> /api/chat (this server) -> Claude <-> search tools over data/inventory.csv
```

Claude never "remembers" stones. It must call the search tools, so every stone, price and count in a reply comes
from the CSV.

## Run it locally (5 minutes)

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...        # from console.anthropic.com
uvicorn server:app --port 8000
# open http://localhost:8000  and click "Ask about inventory"
python tests/test_bot.py                   # 28 checks, no API key needed
```

## Put it on nicediamond.com

1. Deploy this folder to any Python host (Render, Railway, Fly.io, a VPS). Start command:
   `uvicorn server:app --host 0.0.0.0 --port $PORT`. Set the variables from `.env.example`, especially
   `ANTHROPIC_API_KEY` and `ALLOWED_ORIGINS=https://nicediamond.com`.
2. Add one line before `</body>` on the site:
   `<script src="https://YOUR-SERVER/widget.js" defer></script>`

The widget lives in a Shadow DOM, so it will not clash with the site's CSS.

## Hourly inventory updates from your FTP server (laptop push)

The chatbot server can't reach your FTP server from outside, so your laptop does the copying. Once an hour it
checks the CSV on FTP, and if the file has changed it sends the new version to the chatbot. The chatbot validates
it and keeps the previous data if the new file looks wrong.

**One-time setup on the laptop**

1. Copy `laptop/config.example.env` to `laptop/config.env` and fill in:
   - the FTP password (the same one FileZilla uses),
   - `CHATBOT_URL`, the chatbot's web address once deployed,
   - `CHATBOT_UPLOAD_TOKEN`, the same value as `INVENTORY_UPLOAD_TOKEN` on the server.
2. Test it once in a terminal: `python3 laptop/push_inventory.py`. It should print "chatbot updated: ... stones".

**Run it every hour**

- macOS or Linux: run `crontab -e` and add the line below (replace the path):
  `0 * * * * /full/path/to/nicediamond-bot/laptop/run_hourly.sh >> /tmp/inventory_push.out 2>&1`
- Windows: in Task Scheduler, create a task that runs hourly and starts
  `python` with argument `laptop\push_inventory.py`, after loading the settings from `config.env`.
  The easiest route is WSL with the cron line above.

Your laptop must be on for an update to be sent. When it wakes up, the next run catches up on any change.

**What the log says:** the log is at `~/nicediamond_inventory_push.log`. A line saying the chatbot refused the file
means the new file looked wrong (for example, most of the rows are missing). The chatbot keeps the old data until
a good file arrives.

### How the laptop keeps the chatbot current

Each hourly run:
1. Asks the chatbot which file it holds, and checks the FTP file.
2. Sends the file if the chatbot doesn't hold those exact bytes. This also repairs the chatbot after a restart.
3. Reports the run to the chatbot. If no run is reported for 3 hours (`INVENTORY_STALE_MINUTES`), the status page shows `"stale": true`.

Check the status any time at `https://YOUR-ADDRESS/api/inventory/status`.
To resend the file immediately: `python3 laptop/push_inventory.py --force`.

## Option A: the chatbot pulls the CSV from FTP itself (no laptop needed)

Once your FTP host allows the chatbot's address, the server checks the FTP file every `INVENTORY_FTP_INTERVAL_MINUTES`
(default 10) and loads it when it changes. Set these in the host's environment settings (not in code):

- `INVENTORY_FTP_HOST`, `INVENTORY_FTP_PORT`, `INVENTORY_FTP_USER`, `INVENTORY_FTP_FILE`, `INVENTORY_FTP_ENCRYPTION=explicit`
- `INVENTORY_FTP_PASSWORD`: the FTP password. Keep it only in the host's secret settings.

Find the address to allowlist at `https://YOUR-ADDRESS/api/inventory/outbound-ip`. Until the host allows it, the pull
fails harmlessly and the laptop push (below) keeps the data current. `/api/inventory/status` shows `ftp_pull`
with the last result and error.

## Updating inventory

Replace `data/inventory.csv` with the new export (same columns) and restart the server. For a daily refresh, have a cron job
drop the file in place and restart the service.

## What it can do

- Search by shape (100 shapes incl. rose cuts, old euro/mine, kites, alphabets, animals), carat, colorless grade range,
  clarity, fancy color + intensity, budget (total or per carat), lab, cut grade, fluorescence, treatments, pairs, video, and
  free text over the seller comments ("salt & pepper", "chameleon", "silvermist").
- Show cards with photo, specs, price, treatment/pair badges, video and certificate links.
- Record quote / hold requests to `leads.jsonl` (name + email/phone + stock numbers). Wire this to email or your CRM
  in `inventory.record_request`.

## Things to know about your data

- **`Price` is per carat.** It reconciles exactly with `RapList x (1 + Rap%)`. The bot shows total = price x carat and
  the per-carat price.
- **Treatments are always disclosed** (irradiated, HPHT, clarity enhanced, laser drilled): 2,700+ stones have one.
- **No lab-grown field exists in the CSV**, so the bot is instructed never to call a stone natural, untreated or lab-grown.
  Add a column if you want it to answer that.
- **Most stones have no lab report** (only ~2,600 of 10,799 list a lab), and the bot says so.
- Shape codes were mapped to names from the Comments column. These are the least certain; check `SHAPE_NAMES` in
  `inventory.py`: `EPU` (Epaulette), `TPMB`, `TRI` (Triangle), `HMB`, `OT`, `SB`, `SER`, `SQR`.
- Pairs are two rows linked by `Pair Vendor Stock Number`. `Is Matched Pair Separable = N` means sold together.

## Before going public: decide on pricing exposure

nicediamond.com currently puts inventory search behind a login (it is a trade/wholesale site). A public chatbot that
shows stones and prices **bypasses that gate**. Options: set `SHOW_PRICES=false` (bot offers a quote request), or only load
the widget for logged-in users. Also confirm with Nice Diamonds that you may expose this feed publicly.

## Safety and cost controls built in

- API key stays on the server. Per-IP rate limit, message length and history caps, max 5 tool rounds per message.
- Widget escapes all text and rejects non-http(s) image/video URLs.
- Behind a proxy/CDN, make sure the real client IP reaches the app (e.g. `uvicorn --proxy-headers`), or the rate
  limit will see only the proxy.
- Each chat turn costs one or two model calls. Use a smaller Claude model via `CLAUDE_MODEL` to cut cost.

## Showing the chat on the website for logged-in users

1. Set `WIDGET_SHARED_SECRET` on the server (any long random string).
2. In the website's `web.config`, add `<add key="InventoryChatSecret" value="THE_SAME_SECRET" />` under `<appSettings>`.
3. Add `website/chat_token.cs` to the website project. This creates a token that expires after an hour.
4. Add the `@if (User.Identity.IsAuthenticated)` block from `website/layout_snippet.cshtml` to the shared layout or footer.
   Adjust the login check to match how your site tracks logins. Replace `YOUR-CHATBOT-ADDRESS` with the server address.

Anonymous visitors never receive the widget script, and the server refuses any request without a valid, unexpired token.

## Files

| File | Purpose |
|---|---|
| `inventory.py` | Loads/cleans the CSV, search, stone details, overview, quote/hold log |
| `server.py` | FastAPI app, system prompt, tool definitions, Gemini or Claude tool-use loop, login token check, rate and daily limits |
| `static/widget.js` | The embeddable chat UI |
| `static/demo.html` | Local test page |
| `tests/test_bot.py` | Data, search, server and rate-limit tests (Claude stubbed) |
