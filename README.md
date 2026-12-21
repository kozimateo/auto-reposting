<p align="center"><img src="docs/cover.svg" alt="Auto Reposting" width="100%"></p>

# Auto Reposting

**Auto Reposting picks the best clips from a clipping campaign and puts them on the creator's own TikTok and Instagram: fully automatically, after someone approves each one, or as a one-tap native repost.**

In a clipping campaign, dozens of clippers post clips of one creator on their own accounts. A few of those clips deserve a much bigger audience. Auto Reposting finds them, ranks them against what already works on the creator's accounts, schedules the best ones, and gets them out, with credit to the clipper every time.

It learns as it goes. Every post is tracked, and how it performs feeds back into the ranking, so the picks get closer each week to what actually works for that creator.

![Console](docs/console.webp)

---

## Contents

- [What it does](#what-it-does)
- [How a clip moves through it](#how-a-clip-moves-through-it)
- [How clips are scored](#how-clips-are-scored)
- [What holds a clip back](#what-holds-a-clip-back)
- [Three ways to run it](#three-ways-to-run-it)
- [Quick start](#quick-start)
- [Setting it up for a campaign](#setting-it-up-for-a-campaign)
- [Configuration](#configuration)
- [Adding it to a campaign site](#adding-it-to-a-campaign-site)
- [Webhook](#webhook)
- [Importing past reposts](#importing-past-reposts)
- [HTTP routes](#http-routes)
- [Security](#security)
- [Project layout](#project-layout)
- [Tests](#tests)
- [License](#license)

---

## What it does

|                                 |                                                                                                                                                                                                                                                       |
| ------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Learns from past reposts**    | Studies the clips the creator's accounts already reposted and how many views each one gained afterwards. Works out which caption styles, words, lengths and posting hours do best.                                                                    |
| **Takes in campaign clips**     | Clippers submit their post link through a widget on the campaign page. Approved submissions also arrive from the payout platform through a signed webhook, or a CSV upload.                                                                           |
| **Ranks every approved clip**   | Scores each clip from 0 to 100 on how well it fits the creator's reposts and how fast it is already growing on the clipper's account. Every score comes with plain-English reasons.                                                                   |
| **Enforces the campaign rules** | Holds back clips that miss the creator's name or hashtag, use blocked words, run too long, lack the clipper's opt-in, sit on a platform that can't be reposted, or repeat a moment already reposted.                                                  |
| **Schedules the winners**       | Spreads reposts across the day within a daily cap per platform, a minimum gap, and the hours that have worked best.                                                                                                                                   |
| **Posts them**                  | Auto-post mode publishes each clip to TikTok and Instagram through the official APIs, with credit to the clipper in the caption: fully automatic, or after a one-tap approval. One-tap mode prompts the team to use the native Repost button instead. |
| **Keeps the team informed**     | Approval requests, one-tap prompts and post reports go to Discord or Telegram, and a phone page lists everything waiting.                                                                                                                             |
| **Closes the loop**             | Every post is recorded. Native reposts are learned from the views they gain; auto-posts are learned from the creator's own uploads once the accounts are connected.                                                                                   |

Defaults are set for the Lacy campaign on Reach Clipping (caption must say "Lacy" and carry `#Lacy`). Change the creator, name and hashtag in the console to run it for anyone.

## How a clip moves through it

![How a clip moves through Auto Reposting](docs/pipeline.svg)

Clip states: `new` → `scored` or `held` → `picked` → `reposted` (or `skipped`).

## How clips are scored

![How a clip is scored](docs/scoring.svg)

**Channel fit (55%).** A ridge regression trained on past reposts. The target for each repost is the views it gained after the repost, compared with the median for that platform, so it measures "better or worse than a typical repost" rather than raw size. It looks at:

- caption length, word count, hashtags, @mentions
- questions, exclamations, share of capital letters, emoji
- hook words in the first few words (POV, insane, wait, chat…)
- clip length, when known
- individual words that do better or worse than average (needs at least 3 reposts containing the word)

Reposts only count once they have had time to settle (48 hours by default), so a repost from ten minutes ago doesn't teach the model that it flopped.

**Momentum (45%).** How the clip is doing on the clipper's own account right now: views per hour and engagement (likes, comments ×2, shares ×3, per view), each compared with the other approved clips in the campaign.

**Before there is enough history** (fewer than 8 settled reposts), the score is momentum alone. While repost history is thin, the creator's own uploads can be added as extra history by connecting the accounts.

Each clip card shows the reasons behind its score, for example:

```
+ "insane" overperforms on the channel
+ 62,000 views/hour, 3.4x the campaign median
- Longer than usual, which hurts on this channel
! Caption is missing #Lacy
```

## What holds a clip back

A clip is held, with the reason shown, when:

- it hasn't been approved by the campaign yet
- the clipper hasn't opted in to reposts
- the caption doesn't mention the creator or lacks the required hashtag
- the caption contains a blocked word (defaults: hate, exposed, scam, fraud, cringe)
- it's longer than the maximum length (90 s by default)
- in auto-post mode: the clipper hasn't uploaded the original file yet
- in one-tap mode: it's on YouTube or X, which can't be reposted to TikTok or Instagram
- it repeats something already reposted: the same post URL, or a caption that matches 70% or more of a reposted clip's caption (ignoring the creator's name and filler words)

## Three ways to run it

![Three ways to run it](docs/modes.svg)

|                      | Fully automatic                                                                        | With approval                                                             | One-tap native repost                          |
| -------------------- | -------------------------------------------------------------------------------------- | ------------------------------------------------------------------------- | ---------------------------------------------- |
| Settings             | Mode **auto-post**, autopilot on, approval off                                         | Mode **auto-post**, autopilot on, approval on                             | Mode **one-tap**                               |
| What a person does   | Nothing                                                                                | Taps **Approve** once per clip (console, phone page, Discord or Telegram) | Opens the clip and taps **Repost** in the app  |
| What goes out        | A new post on the creator's TikTok and Instagram, captioned with credit to the clipper | Same, once approved                                                       | A native repost of the clipper's original post |
| Where the views land | The creator's post                                                                     | The creator's post                                                        | The clipper's post                             |
| Needs                | The clipper's original file, connected accounts                                        | Same                                                                      | Nothing extra                                  |

**Auto-post** uses TikTok's Content Posting API (Direct Post, chunked upload) and Instagram's Reels publishing API (container, status poll, publish). Instagram fetches each video from a signed link on your server that expires after an hour. Each post's caption comes from a template, by default:

```
{hook}

clip by @{clipper}
{hashtags}
```

`{hook}` is the first line of the clipper's caption without hashtags or mentions. Failed posts are kept with the error and can be retried from the console. TikTok shows API posts as private until TikTok has audited the app, so submit it for audit before going live; Instagram posts publicly straight away (up to 100 API posts per 24 hours).

**One-tap** exists because neither platform offers an API for the Repost button, and pressing it with a bot breaks their terms and risks the account. The tool automates everything around the tap:

![One-tap mode](docs/repost-loop.svg)

1. The prompt arrives in Discord or Telegram, or the team checks the phone page.
2. **Open** goes straight to the clip in the TikTok or Instagram app.
3. They tap Repost: on TikTok it's **Share → Repost**, on Instagram it's the **Repost icon** under the Reel.
4. **Done** records it.

![Phone page and widget](docs/phone-and-widget.webp)

## Quick start

Needs Python 3.11 or newer.

```bash
git clone https://github.com/kozimateo/auto-reposting
cd auto-reposting
pip install -r requirements.txt

python samples/demo.py                   # optional: invented history and clips
AUTOREPOST_DB=data/demo.db python run.py
```

Open http://127.0.0.1:8120. Without `ADMIN_TOKEN` the console only answers on the same machine.

## Setting it up for a campaign

1. **Host it** on any server with a public https address. Set `PUBLIC_BASE_URL`, `ADMIN_TOKEN` and `ALLOWED_HOSTS`.
2. **Choose where messages go.** Create a Discord channel webhook (Channel settings → Integrations → Webhooks) and set `DISCORD_WEBHOOK_URL`. For Telegram, create a bot with @BotFather, add it to the team chat, and set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Press **Send test prompt** in the console to check.
3. **Pick a mode and set the rules** in the console: mode, approval, creator name, required name and hashtag, threshold, daily caps, gap, blocked words, caption template.
4. **Import past reposts** so it can start learning straight away (see [Importing past reposts](#importing-past-reposts)).
5. **Feed it clips.** Embed the widget on the campaign page, send the payout platform's approved submissions to the webhook, or upload a CSV.
6. **Connect the accounts** (needed for auto-post, optional for one-tap, where it adds the creator's own uploads as extra history):
   - TikTok: an app at developers.tiktok.com with Login Kit and the Content Posting API; scopes `user.info.basic`, `video.list`, `video.publish`; submit it for audit so posts can be public.
   - Instagram: a Meta app with "Instagram API with Instagram Login"; scopes `instagram_business_basic`, `instagram_business_content_publish`; the account must be a Business or Creator account.
   - Redirect URIs: `{PUBLIC_BASE_URL}/oauth/tiktok/callback` and `{PUBLIC_BASE_URL}/oauth/instagram/callback`. Then press **Connect** in the console and sign in once. Tokens are encrypted and refreshed automatically.
7. **Turn on autopilot** once the picks look right. Until then, press **Schedule post** (or **Pick for repost**) yourself.

## Configuration

| Variable                                    | Purpose                                                                                                  |
| ------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `ADMIN_TOKEN`                               | Console password. Required on any public host.                                                           |
| `PUBLIC_BASE_URL`                           | Public https address, e.g. `https://reposts.example.com`. Used in prompt links, the widget and OAuth.    |
| `ALLOWED_HOSTS`                             | Host names the server answers to, comma separated. Default `127.0.0.1,localhost`.                        |
| `WEBHOOK_SECRET`                            | Shared secret for `/api/submissions`.                                                                    |
| `DISCORD_WEBHOOK_URL`                       | Discord channel webhook for approvals, prompts and post reports.                                         |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`    | Telegram bot and chat for the same messages.                                                             |
| `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET` | TikTok app: posting in auto-post mode, reading the creator's uploads.                                    |
| `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET`  | Meta app: posting Reels in auto-post mode, reading the creator's Reels.                                  |
| `AUTOREPOST_MAX_UPLOAD_MB`                  | Largest clip file accepted, default 300.                                                                 |
| `INSTAGRAM_API_VERSION`                     | Graph API version, default `v27.0`.                                                                      |
| `AUTOREPOST_SECRET_KEY`                     | Fernet key that encrypts stored OAuth tokens and signs links. Generated into `data/secret.key` if unset. |
| `AUTOREPOST_DB`                             | SQLite path, default `data/autorepost.db`.                                                               |
| `AUTOREPOST_WORKER_SECONDS`                 | Background loop interval, default 600. `0` turns it off.                                                 |
| `HOST`, `PORT`                              | Bind address, default `127.0.0.1:8120`.                                                                  |

Rules set in the console:

| Rule                             | Default                                                   |
| -------------------------------- | --------------------------------------------------------- |
| Mode                             | one-tap (switch to auto-post once accounts are connected) |
| Hold each auto-post for approval | off                                                       |
| Caption template                 | `{hook}` / `clip by @{clipper}` / `{hashtags}`            |
| Creator name                     | Lacy                                                      |
| Caption must mention             | Lacy                                                      |
| Required hashtag                 | `#Lacy`                                                   |
| Score threshold (autopilot)      | 72                                                        |
| Reposts per day                  | 3 on TikTok, 3 on Instagram                               |
| Minutes between reposts          | 120                                                       |
| Max clip length                  | 90 s                                                      |
| Learn from reposts after         | 48 h                                                      |
| Autopilot                        | off                                                       |

The background worker runs every 10 minutes. Each run reads the creator's uploads (if connected), retrains, scores new clips, picks with autopilot, then either publishes the approved picks that have come due (auto-post) or sends their prompts (one-tap).

## Adding it to a campaign site

Paste this where clippers submit work:

```html
<div id="auto-reposting"></div>
<script src="https://reposts.example.com/embed.js" data-accent="158AF3" async></script>
```

`data-accent` sets the button colour to match the host site (hex, no `#`). The form asks for the clipper's handle, the link to their TikTok or Instagram post, the caption, the original video file (needed for auto-post) and an opt-in checkbox. New submissions wait for campaign approval. The form accepts 10 submissions per IP per hour.

## Webhook

Send approved submissions from the payout platform as JSON: one object, a list, or `{"submissions": [...]}`. Send the same clip again later with fresh numbers to keep momentum and repost tracking current. Fields a later call leaves out keep their stored values, and an opt-in can't be withdrawn by an update.

```bash
TS=$(date +%s)
BODY='{"clipper":"someclipper","post_url":"https://www.tiktok.com/@someclipper/video/1","caption":"Lacy loses it #Lacy","views":120000,"likes":9000,"approved":true,"consent":true}'
SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$WEBHOOK_SECRET" | cut -d' ' -f2)
curl -X POST https://reposts.example.com/api/submissions \
  -H "Content-Type: application/json" \
  -H "X-Autorepost-Timestamp: $TS" \
  -H "X-Autorepost-Signature: sha256=$SIG" \
  -d "$BODY"
```

| Field                                  | Required | Notes                                                                    |
| -------------------------------------- | -------- | ------------------------------------------------------------------------ |
| `clipper`                              | yes      | Handle, with or without @                                                |
| `post_url`                             | yes      | https link to the clipper's post                                         |
| `platform`                             | no       | `tiktok`, `instagram`, `youtube` or `x`; guessed from the URL if missing |
| `caption`                              | no       |                                                                          |
| `views`, `likes`, `comments`, `shares` | no       | Current numbers on the clipper's post                                    |
| `posted_at`                            | no       | ISO 8601 or Unix seconds                                                 |
| `duration_s`                           | no       | Clip length                                                              |
| `approved`                             | no       | Campaign approval                                                        |
| `consent`                              | no       | Clipper's opt-in to reposts                                              |
| `external_id`                          | no       | Your id for the submission; defaults to a hash of the URL                |
| `campaign`                             | no       | Campaign name                                                            |

Signatures are checked in constant time, and any older than 5 minutes are rejected. The same columns work for the CSV import in the console.

## Importing past reposts

The platforms don't let tools read an account's Reposts tab, so history from before the tool comes from the team. Paste links into **Repost history** in the console, one per line:

```
https://www.tiktok.com/@clipper/video/7412345678901234567
https://www.instagram.com/reel/C9abcdefgh/
```

You can also upload a CSV with more detail:

```csv
post_url,caption,views,views_at_repost,reposted_at
https://www.tiktok.com/@clipper/video/7412345678901234567,Lacy goes insane #Lacy,1840000,310000,2026-11-02T20:15:00Z
```

Links that match a known submission reuse its caption and numbers. For the rest, the views gained are `views − views_at_repost` (or `views` if the starting count isn't known). Reposts made through the tool are recorded automatically.

![Ranking](docs/ranking.webp)

## HTTP routes

| Route                                                   | Access       | Purpose                                            |
| ------------------------------------------------------- | ------------ | -------------------------------------------------- |
| `GET /`                                                 | admin        | Console                                            |
| `GET /api/state`                                        | admin        | Clips, picks, history, rules                       |
| `POST /api/settings`                                    | admin        | Update rules                                       |
| `POST /api/import`                                      | admin        | CSV of submissions                                 |
| `POST /api/import-reposts`                              | admin        | Past reposts (text or CSV)                         |
| `POST /api/clips/{id}/approve`                          | admin        | Approve or unapprove                               |
| `POST /api/clips/{id}/pick`                             | admin        | Schedule a post or repost                          |
| `POST /api/clips/{id}/file`                             | admin        | Attach the clip's original file                    |
| `POST /api/clips/{id}/reposted`                         | admin        | Record a repost made outside a prompt              |
| `POST /api/clips/{id}/skip`, `/restore`                 | admin        | Skip or bring back                                 |
| `DELETE /api/picks/{id}`                                | admin        | Unschedule                                         |
| `POST /api/picks/{id}/approve`                          | admin        | Approve a held auto-post, or retry a failed one    |
| `POST /api/picks/{id}/done`                             | admin        | Mark a pick reposted                               |
| `POST /api/tick`                                        | admin        | Run the worker now                                 |
| `POST /api/test-notify`                                 | admin        | Send a test prompt                                 |
| `GET /embed`, `GET /embed.js`                           | public       | Clipper widget                                     |
| `POST /api/submit`                                      | public       | Widget submission (rate limited)                   |
| `POST /api/submissions`                                 | signed       | Webhook                                            |
| `GET /open/{id}`                                        | signed link  | Opens the clip                                     |
| `GET`/`POST /done/{id}`, `/skip/{id}`, `/approve/{id}`  | signed link  | Confirm a repost, skip, or approve                 |
| `GET /picks`                                            | signed link  | Phone page: approvals or due reposts               |
| `GET /media/{name}`                                     | signed link  | Clip file for Instagram's fetcher (expires in 1 h) |
| `GET /connect/{platform}`, `/oauth/{platform}/callback` | admin, OAuth | Account connection                                 |
| `GET /healthz`                                          | public       | Health check                                       |

## Security

- **Console.** Password via `ADMIN_TOKEN`, with a signed, HTTP-only, SameSite=Strict session cookie or a bearer token. Without a password it only answers on localhost.
- **Prompt links** are HMAC-signed per action and per pick. Opening a done, skip or approve link shows a confirmation button; only the button press changes anything. That way, chat apps that fetch links for previews can't mark a clip done on their own. Link previews are also switched off in the prompts.
- **Phone page.** Its link is signed. Anyone holding it can approve posts or mark reposts, so share it only with the account team.
- **Clip files** are only accepted as MP4 or MOV and are served to Instagram on signed links that expire after an hour.
- **Webhook.** HMAC-SHA256 over `timestamp.body`, with a 5-minute window.
- **OAuth tokens** are encrypted at rest with Fernet and refreshed automatically.
- **Requests.** Cross-site POSTs are refused. A Content-Security-Policy is set on every page; only `/embed` can be framed. The server only answers to the hosts in `ALLOWED_HOSTS`.
- **Clipper data.** Only what clippers submit: handle, post link, caption and, for auto-post, the video file.

## Project layout

![What connects to what](docs/architecture.svg)

```
autorepost/
  engine.py      pipeline: ingest, history, training, scoring, scheduling, approvals, publishing, prompts, worker
  model.py       ridge taste model, keyword lift, best hours, explanations
  scoring.py     rules, momentum, duplicates, final score
  features.py    caption and timing features
  notify.py      Discord and Telegram messages
  db.py          SQLite schema and settings
  http.py        small JSON HTTP client (swappable in tests)
  platforms/     TikTok and Instagram clients (OAuth, own uploads, publishing)
pages/           console, widget, sign-in
static/          stylesheet and widget loader
samples/demo.py  demo database with invented data
tests/           engine and HTTP tests
run.py           FastAPI app and worker
```

## Tests

```bash
pip install pytest
python -m pytest -q
```

30 tests cover:

- learning from settled reposts while ignoring fresh ones
- keyword lift and explanations
- the campaign rules and momentum
- duplicate detection
- the fully automatic cycle: autopilot picks, both platforms publish, the caption credits the clipper, nothing posts twice
- the approval cycle: picks wait, the approval prompt goes out, nothing posts until approved
- auto-post failures are recorded, and clips without a file are held
- the one-tap cycle: pick, prompt (sent once), open, done, then views gained flow back into training
- daily caps and gaps
- the opt-in and platform checks
- partial webhook updates
- importing past reposts
- token encryption and signed links
- webhook signatures, the Telegram client, TikTok's chunked upload and Instagram's container polling
- the console, widget (with file upload), signed media links, webhook, approve and one-tap routes (including that a GET never changes anything)

CI runs ruff and the tests on every push.

## License

MIT
