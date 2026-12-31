# Sietch

**Real-time analytics and automation platform for game communities.**

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![MySQL](https://img.shields.io/badge/MySQL-aiomysql-4479A1?logo=mysql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Gemini](https://img.shields.io/badge/Google_Gemini-AI_summaries-8E75B2?logo=googlegemini&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-video_pipeline-007808?logo=ffmpeg&logoColor=white)

Sietch watches a community's game server, turns what happens there into analytics, leaderboards and alerts, sums up
players with AI, and turns match recordings into short highlight videos. Members and staff use it through Discord.

In *Dune*, a sietch is the place a desert community calls home.

![Server activity over seven days, with average and peak players and a release marker](docs/images/activity.png)

<sub>Drawn by Sietch from made-up data.</sub>

## What it does

- **Live monitoring.** Polls the game server every 30 seconds, keeps one live status card up to date, and tells
  members who opted in when the server fills up.
- **Player analytics.** Activity from the last 24 hours to all time, busy hours, new and returning players per month,
  week-over-week numbers, and lines on the graph for each release.
- **Leaderboards and stats.** Season scoreboard drawn as an image, player cards, weapon breakdowns and head-to-head
  comparisons, for the current season and for all time.
- **AI player summaries.** A server manager asks about a player and gets a short paragraph: how much they play, how good
  they are next to the server average, and how this season compares. Google Gemini writes it from the statistics alone,
  without the player's name.
- **Highlight videos.** A nightly job reads match recordings, scores the best moments, renders them as vertical 60 fps
  clips and, once a reviewer approves, posts them to social media.
- **Staff tools.** Player reports from inside the game, hours each admin was on, moderation and event logs, and
  release notes for players and for staff.
- **Community.** Game accounts linked to members, roles that follow the in-game rank, activity levels and welcomes.

<img src="docs/images/leaderboard.png" alt="Season scoreboard with cards for the top three and a table below" width="560">

<sub>Drawn by Sietch from made-up data.</sub>

## How it works

```mermaid
flowchart LR
    GS[Game server] -- "status queries, every 30 s" --> APP
    GDB[(Game rank database)] --> APP
    APP["Sietch service<br/>async Python"] <--> DB[(Sietch database<br/>samples, hourly totals, state)]
    APP -- "statistics, no names" --> AI[Google Gemini]
    AI -- "short summary" --> APP
    APP --> UI[Cards, graphs, alerts, commands]
    GS -- "match recordings" --> JOB["Nightly video job<br/>parse, score, render"]
    JOB -- "finished clips" --> APP
    APP -- "approved clips" --> SOCIAL[Social platforms]
```

Some of the engineering behind it:

- **AI that sees only numbers.** The model gets statistics with stand-ins for the player and weapon names, and the real
  names are put in afterwards. Bans and reports never reach it: the service writes that line itself. If the model fails,
  is over its limit or mixes up the weapons, the reply is the plain numbers instead. See
  [`utils/summary.py`](utils/summary.py).
- **Long history, small tables.** Every poll is stored raw and added to hourly totals in the same step. Raw samples
  are deleted after 30 days, and the hourly totals behind every longer view are kept. Failed polls are stored as gaps,
  so downtime never looks like an empty server.
- **Alerts that don't repeat.** An alert needs a sustained player count, re-arms only after the server has
  emptied again, and has a cooldown. The state is in the database and an alert is reserved there before it is sent, so
  a restart doesn't send it twice.
- **A binary replay parser.** [`clips/demo.py`](clips/demo.py) reads GoldSrc demo files frame by frame with the
  standard library alone, finds the highlights, and writes a copy in which the camera follows one player and that
  player's own screen effects and sounds are put back.
- **Rendering without dropped frames.** The game writes the picture frame by frame while sound is recorded in a
  separate pass. The two are lined up by a short chirp placed in the recording, like a film clapperboard.
- **Safe to interrupt.** Files are written whole or not at all, finished clips are remembered, a lock stops
  overlapping runs, and one failed clip or graph doesn't stop the rest.
- **Never blocks.** Database and network calls are async, and images are drawn in worker threads.
- **Tested offline.** More than 300 tests run without a game server, a database or a network.

## What it works with

| Part | Works with |
| --- | --- |
| Live status, activity history, alerts | Any game server that answers Valve's A2S queries |
| Player stats, leaderboards, players per month, admin hours | Counter-Strike 1.6, with rank data in the MySQL tables read by [`utils/database.py`](utils/database.py) (`rank_system`, `weapon_kills`) |
| AI player summaries | The same, with a Gemini API key |
| Account links, rank roles, in-game reports | The same, with a players database written by the game server's own plugins |
| Highlight videos | Counter-Strike 1.6, with match recordings marked by a companion server plugin that isn't in this repository |
| Logs, welcomes, roles, activity levels, release notes | Any Discord server |

The rank and players databases have to exist for the service to start, even if you only use the first row. Another game
needs its own version of the queries in `utils/database.py`; the monitoring, analytics and community parts don't
depend on the game.

## Getting started

You need Docker with Compose v2 (or Python 3.12+), MySQL, and a Discord application with the Server Members and
Message Content intents turned on.

```bash
cp .env.example .env        # then fill it in
docker compose up -d --build
docker compose logs -f bot
```

Inside a container `127.0.0.1` is the container itself: for a MySQL on the same machine, set
`DB_HOST=host.docker.internal`. For local development, `docker compose --profile local-db up -d` also starts a MySQL;
set `DB_HOST=mysql` for it. Sietch creates its own database on startup, and the game's databases are yours to import.

Without Docker: `pip install -r requirements.txt`, then `python bot.py`.

### Make it yours

Everything players see that belongs to one community is a setting. Four are required, and the service names any that
are missing instead of starting:

| Setting | |
| --- | --- |
| `DISCORD_TOKEN` | Token of your Discord application |
| `COMMUNITY_NAME` | Shown on every card and on the videos |
| `SERVER_IP` | The game server to watch (`SERVER_PORT` defaults to 27015) |
| `DB_NAME_BOT` | Name of Sietch's own database |

These shape how it looks and what is on. A blank link leaves its button or field out:

| Setting | |
| --- | --- |
| `COMMUNITY_SINCE`, `GAME_NAME`, `SERVER_LABEL`, `BRAND_COLOR` | Year founded, game name, short server name, card colour |
| `CONNECT_ADDRESS`, `JOIN_HINT`, `WEBSITE_URL`, `LEADERBOARD_URL` | How players join, and links |
| `DONATE_URL`, `DONATE_SMALLEST` | Donation link, and the smallest amount to mention |
| `SPECTATOR_NAMES` | Connected clients that aren't players, left out of every count |
| `GEMINI_API_KEY`, `SUMMARY_USER_ID` | Turn on AI summaries, and the one member who can ask for them |
| `CLIPS_LOGO`, `CLIPS_CAPTION`, `CLIPS_HASHTAGS` | Look and text of the videos |

For the status card, a picture named `utils/maps/<map name>.jpg` is used for that map.

Everything that posts to a channel is off until you set `GUILD_ID` (your Discord server) and that channel's ID. [`.env.example`](.env.example) lists all settings,
[`docs/operations.md`](docs/operations.md) explains how each part behaves, and [`clips/README.md`](clips/README.md)
covers the video job. [`examples/arabian-servers`](examples/arabian-servers/community.env) is a complete example, from
the Counter-Strike 1.6 community that Sietch was built for and runs in.

## Commands

| | |
| --- | --- |
| `/online` `/ip` | Who is playing now, and how to join |
| `/rankstats` `/weaponstats` `/compare` | One player's stats, weapons, or two players side by side |
| `/top` `/topweapon` `/serverstats` | Leaderboards and totals |
| `/link` `/unlink` `/rank` | Connect a game account and show its rank |
| `/level` `/xptop` | Activity levels |
| `/server-activity` `/admin-activity` | Staff: activity graph and admin hours |
| `/summarize` | One chosen member: an AI-written summary of a player |
| `/clips` `/clips-queue` `/clips-run` `/clips-one` | Staff: highlight videos |

The stats commands also have a `-history` version for all seasons together.

## Project layout

```
bot.py        Entry point: database pools, loading the features, shutdown
cogs/         Features: stats, monitoring, AI summaries, reports, accounts, clips, levels, logs
utils/        Data access, analytics, AI summaries, image rendering, publishing, settings
clips/        The nightly video job, which runs on the host
examples/     Settings of a real community
tests/        Offline test suite
legacy/       The first data source, a scraper that is no longer used
```

## Tests

```bash
python -m unittest discover -s tests
```
