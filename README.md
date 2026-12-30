# Scanner Page

Automated pipeline: Broadcastify audio → Whisper STT → Ollama (local) → Claude polish → Facebook Page post.

Works with any Broadcastify feed. Configured by default for Chagrin Valley Dispatch.

## Data flow

```mermaid
flowchart TD
    A([Broadcastify Stream]) -->|MP3 audio| B[capture.py\n60s chunks]
    B -->|raw bytes| C{Silent?}
    C -->|yes| B
    C -->|no| D[transcribe.py\nWhisper local]
    D -->|transcript text| E{Seen before?\ndb.py}
    E -->|yes - skip| B
    E -->|no| F{keyword_check\nclassify.py}
    F -->|no keywords| G[log + skip]
    G --> B
    F -->|keywords matched| H[local_classify\nOllama llama3.2]
    H -->|NO_INCIDENT| G
    H -->|INCIDENT| I[summarize.py\nClaude API]
    I -->|polished summary| R[review.py\nClaude API]
    R --> J[db.py\nSave incident]
    J -->|minor, private or repeat| Q[Dashboard only]
    J -->|news| K{Cooldown OK?}
    K -->|no| L[Saved, not posted\nretried next chunk]
    L -->|cooldown clears| M
    K -->|yes| M[post.py]
    M --> N([Facebook Page])
    M --> O([incidents.txt])
    M --> P([post_queue.json])

    style A fill:#4a90d9,color:#fff
    style N fill:#27ae60,color:#fff
    style I fill:#8e44ad,color:#fff
    style H fill:#e67e22,color:#fff
```

## What gets left out before publishing

`privacy.py` removes house numbers, apartment numbers and license plates from the dashboard and Facebook posts, and
moves map pins to a rough grid (up to about 280 m off). The database and the local `queue` and `text` backends keep
the original text.

`review.py` then decides what is posted. Only fires, crashes with injuries or real damage, shootings and shots fired,
stabbings, people with a weapon out, and road hazards are posted, once per event and only when
the post says where it happened. These stay on the dashboard and are
never posted: medical calls, domestic disputes, welfare checks, deaths, sexual offences and anything involving a child.
It also removes private people's names from both places. If the review fails, the incident is saved but not published.

## Quick start

```bash
# 1. Install system deps
brew install ffmpeg
brew install ollama && ollama pull llama3.2:3b

# 2. Python deps
cd scanner-page
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 3. Configure (copy and edit)
cp .env.example .env

# 4. Run (prints to console by default)
POST_BACKEND=print python main.py
```

## Configuration

All settings live in `.env`. Copy `.env.example` to get started:

| Variable | Default | Description |
|---|---|---|
| `BROADCASTIFY_FEED_URLS` | 5 Cleveland-area feeds | Feeds to follow, separated by commas; only the feed number in each is used |
| `BROADCASTIFY_MAX_FEEDS` | `5` | How many feeds your Broadcastify plan covers; the scanner won't start with more |
| `BROADCASTIFY_KEY_ID` | — | Key ID (`kid`) of your licensed Feed Catalog key |
| `BROADCASTIFY_KEY_SECRET` | — | The key's secret, shown only once when you create it |
| `BROADCASTIFY_KEY_ISSUER` | — | Issuer (`iss`) shown with the key |
| `COMMUNITY_NAME` | `Chagrin Valley` | Short name, used in logs |
| `COMMUNITY_DESC` | `Chagrin Falls and surrounding Cuyahoga County communities` | Used in Claude prompt |
| `ANTHROPIC_API_KEY` | — | Required for Claude polish step |
| `OLLAMA_MODEL` | `llama3.2:3b` | Local model for incident classification |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama server address |
| `POST_BACKEND` | `queue` | `queue`, `text`, `facebook`, or `print` |
| `TEXT_OUTPUT_FILE` | `incidents.txt` | Output path for `text` backend |
| `FB_PAGE_ID` | — | Facebook Page ID for `facebook` backend |
| `FB_PAGE_ACCESS_TOKEN` | — | Page access token for `facebook` backend |

### Broadcastify access

Automated listening needs a Broadcastify developer licence; an ordinary or Premium login gets the account blocked.

1. Apply at https://bcfy.io/dev/apply/, then create a key at https://bcfy.io/dev/keys/ and put it in `.env`
2. Find your feed on broadcastify.com. Its number is in the address: `broadcastify.com/listen/feed/XXXXX`

Details: [docs/specs/broadcastify-feed-catalog.md](docs/specs/broadcastify-feed-catalog.md)

### Example: configuring for a different community

```
BROADCASTIFY_FEED_URLS=99999
BROADCASTIFY_KEY_ID=your-key-id
BROADCASTIFY_KEY_SECRET=your-key-secret
BROADCASTIFY_KEY_ISSUER=your-issuer
COMMUNITY_NAME=Akron Metro
COMMUNITY_DESC=Akron and surrounding Summit County communities
```

## Pipeline

```
stream → whisper (free, local)
       → keyword filter (free, instant)
       → ollama classify (free, local)
       → claude polish (API, ~pennies/month — only on confirmed incidents)
       → post/queue
```

## Backends

| `POST_BACKEND` | Behavior |
|---|---|
| `queue` (default) | Appends to `post_queue.json` for manual review |
| `text` | Appends formatted entries to `incidents.txt` (or `TEXT_OUTPUT_FILE`) |
| `facebook` | Posts directly to a Facebook Page via the Graph API |
| `print` | Prints formatted post to stdout |

### Facebook setup

1. Create a Facebook Page and a long-lived Page access token with `pages_manage_posts` permission
2. Set `FB_PAGE_ID=<page id>` and `FB_PAGE_ACCESS_TOKEN=<token>` in `.env`
3. Set `POST_BACKEND=facebook`

Stream alarms are macOS notifications only — they are not posted to Facebook.

## Running as a background service (macOS)

The pipeline is designed to run continuously. Use launchd to keep it running automatically at login and restart it if it crashes.

### Install

```bash
# Copy the plist to LaunchAgents
cp com.billford.scanner.plist ~/Library/LaunchAgents/

# Load and start it
launchctl load ~/Library/LaunchAgents/com.billford.scanner.plist
```

### Common commands

```bash
# Check status (shows PID and last exit code)
launchctl list | grep scanner

# View live logs
tail -f ~/sdr-broadcast/scanner-page/scanner.log

# Stop
launchctl stop com.billford.scanner

# Start
launchctl start com.billford.scanner

# Remove completely (won't restart on login)
launchctl unload ~/Library/LaunchAgents/com.billford.scanner.plist
```

Logs go to `scanner.log` in the project directory. The service auto-restarts with a 30-second throttle if it crashes repeatedly.

## Whisper backend

| `WHISPER_BACKEND` | Behavior |
|---|---|
| `local` (default) | Uses `openai-whisper` package locally (free, ~150 MB model download) |
| `openai` | Uses OpenAI Whisper API (requires `OPENAI_API_KEY`) |

## Files

| File | Purpose |
|---|---|
| `main.py` | Main loop |
| `capture.py` | Broadcastify stream capture + silence detection |
| `transcribe.py` | Whisper transcription |
| `classify.py` | Keyword pre-filter + Ollama local classification |
| `summarize.py` | Claude API polish step |
| `review.py` | Decides what is posted; removes names and repeats |
| `post.py` | Facebook / text / queue posting |
| `db.py` | SQLite incident log + dedup |
| `config.py` | All configuration |

## Stream resilience

When a Broadcastify feed goes offline (feeder down, etc.) the pipeline:

1. Retries quickly — 5s, 10s, 20s — to recover from brief dropouts
2. After 3 consecutive failures, fires a **stream-down alarm**: macOS notification (Sosumi sound)
3. Switches to a **10-minute retry interval** to keep logs quiet until the feed recovers
4. Logs `"Stream reconnected — clearing alarm"` and resets when the feed comes back

Broadcastify 404 "Not Available" means the feeder is offline — it is not a payment or authentication issue. Both Cleveland feeds are free (`isPremium: false`).

## Post cooldown

`POST_COOLDOWN_MINUTES` (default: 5) prevents duplicate posts for the same incident type in a short window. Incidents blocked by the cooldown are **saved to the DB** and automatically posted once the cooldown clears — nothing is dropped.

## Notes

- `ffmpeg` is required by openai-whisper for MP3 decoding.
- Incidents are always saved to `incidents.db` regardless of backend.
- Review `post_queue.json` to approve posts before going live.
- The Whisper `base.en` model is English-only and fast. Use `base` for multilingual feeds.
