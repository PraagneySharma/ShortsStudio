# Daily autopilot

The autopilot finds new videos from the channels and searches you choose,
turns each one into a Top 5 Short (the same pipeline as the **Auto** page),
and uploads it to your YouTube channel. A Windows scheduled task runs it once
a day.

```powershell
py -3.13 -m shorts_builder daily init       # 1. create automation.json
py -3.13 -m shorts_builder daily auth       # 2. sign in to YouTube once
py -3.13 -m shorts_builder daily run --dry-run    # 3. see which videos it would use
py -3.13 -m shorts_builder daily run --no-upload --count 1   # 4. render one, check it
py -3.13 -m shorts_builder daily install --time 10:00        # 5. run every day
py -3.13 -m shorts_builder daily status     # what was made and uploaded
py -3.13 -m shorts_builder daily review     # weekly review now (also runs by itself)
```

`run_daily.bat` runs one batch by double-click. `daily uninstall` removes the
scheduled task.

## 1. Google sign-in (one time, about 10 minutes)

1. Open <https://console.cloud.google.com/>, create a project (any name).
2. **APIs & Services > Library**: enable **YouTube Data API v3** and
   **YouTube Analytics API** (the weekly review reads retention and
   swipe-away numbers from it).
3. **APIs & Services > OAuth consent screen** (Google Auth Platform):
   choose **External**, fill in the app name and your email, and add
   yourself under **Test users**. Then go to **Audience** and click
   **Publish app** so it is *In production*. While an app stays in
   *Testing*, Google expires its sign-in after 7 days and the daily task
   stops uploading. You will see an "unverified app" warning when you sign
   in; that is expected for a personal app, click **Advanced > Go to ...**.
4. **Credentials > Create credentials > OAuth client ID**, type
   **Desktop app**. Download the JSON and save it as
   `.private\client_secret.json` in the Shorts Studio folder.
5. Run `py -3.13 -m shorts_builder daily auth`, pick the channel's Google
   account (choose the brand account if your Shorts channel is one), and
   allow access. The token is saved as `.private\youtube_token.json`.
   Delete that file to sign out. Both files are ignored by Git.

## 2. Settings (`automation.json`)

| Key | Meaning |
|---|---|
| `videos_per_day` | Shorts to make per run (default 10) |
| `sources` | List of `{"channel": "@Name", "recent": 30}`, `{"search": "text", "limit": 15}` (add `"newest": true` for newest uploads first) or `{"playlist": "url"}`. Sources take turns, so one channel can't fill the whole day. |
| `min_video_minutes`, `max_video_minutes` | Source video length range; Shorts and very long streams are skipped |
| `retry_skipped_after_days` | Videos skipped for having no "most replayed" data are tried again after this many days |
| `upload` | `false` renders only and keeps the Shorts queued |
| `privacy` | `public`, `unlisted` or `private` |
| `publish_interval_minutes` | `0` posts right away. `90` uploads each Short as scheduled, going public 90, 180, 270... minutes after the run, so the day's posts are spread out |
| `tags`, `description_footer` | Added to every upload |
| `delete_source_clips` | Delete the downloaded sections after a Short renders |
| `trending` | Each run reads Google Trends (`geo`, default US) and picks up to `max_topics` trending people, games or events (e.g. Kai Cenat, GTA 6), each with the angle most likely to get views (FUNNIEST, RAGE, CRAZIEST...). With `OPENROUTER_API_KEY` an AI picks them; otherwise a simple name check finds people. It searches YouTube for `search` (default `{name} {angle} moments`), puts those first in the queue and titles the Short "Top 5 <name> <ANGLE> Moments". Names in `watchlist` jump ahead whenever they trend. `"enabled": false` turns it off. |
| `source_blocklist` | Videos from big rights holders (leagues, broadcasters, labels, studios) are skipped, and so is any channel whose clips already got one of our Shorts claimed. Add names under `"channels"`. `"skip_claimed_channels": false` or `"enabled": false` turns it off. |
| `audio` | `"mode"`: `auto` replaces a clip's sound with royalty-free music when the captions mark music in it or almost nobody talks; `replace` does it for every clip; `original` never does. See *Copyright claims* below. |
| `client_secret_file` | Another path to the OAuth client JSON |

For AI hook captions in the scheduled run, set the key for your Windows user
once: `setx OPENROUTER_API_KEY "sk-or-..."` (open a new terminal afterwards).
Without it the simple fallback captions are used.

## Weekly review

Once a week the daily run first looks back at every Short uploaded in the
last 5 weeks and writes `reports\weekly_review_YYYY-MM-DD.md`:

- **Winners and weakest**: each Short's views, how many viewers stayed
  instead of swiping away (engaged views / views), average % viewed, likes
  and subscribers, all measured over the Short's first 7 days so old and new
  Shorts compare fairly. Shorts younger than 3 days are listed but not
  judged.
- **Why**: winners vs losers by creator, source, title word (FUNNIEST,
  CRAZIEST...), opening hook, clip length, Short length, trending picks,
  clips from the creator's own channel, and publish hour. With
  `OPENROUTER_API_KEY` an AI adds a short read of the reasons.
- **Where viewers leave**: the retention curve split by clip, in play order.

What it learns is saved in `.private\learned.json` and used from the next
run on. Nothing changes until 8 Shorts are old enough to judge, and small
groups are pulled towards the channel average so one lucky Short can't swing
the plan.

- Sources whose Shorts get more views get more slots each day (up to 2.5x);
  weaker ones get fewer (down to 0.4x, never zero, so they can recover).
  Sources used in the last 3 days step back so every source gets turns.
- **Clip length is an experiment.** Each Short uses 10 or 14 second clips
  (a 40 or 56 second Short). They take turns until one clearly wins;
  then it gets 60% of Shorts and the others keep being tested.
- The caption writer is shown the title words and opening hooks of the best
  and weakest Shorts, and told to lean towards what worked.

`"weekly_review": {"enabled": false}` turns it off; `"learn": false` keeps
the report but changes nothing.

**Every channel is reviewed on its own**: its own report
(`reports\weekly_review_YYYY-MM-DD_<Name>.md` for extra channels), its own
`learned.json` and its own sign-in. The speech and split-screen channels test
the length of their single clip (30/42/55s and 15/22/29s) and their AI title
writer gets the same lessons.

**One-time step after updating:** enable **YouTube Analytics API** in the
Google Cloud console (APIs & Services > Library), then run
`py -3.13 -m shorts_builder daily auth --all`. It signs every channel in again
one after another; for each one pick that channel and tick every permission,
so the sign-in includes read-only YouTube Analytics. A channel that isn't
signed in again only gets public view and like counts in its review.

## Copyright claims

Clip length is not what decides a claim: Content ID can match a few seconds.
**Short length decides what a claim costs.** YouTube
[blocks any Short over one minute worldwide](https://support.google.com/youtube/answer/15424877)
while it has an active claim. So the daily Top 5 Shorts use four clips and stay
under 60 seconds: they are numbered 5 to 2 and the #1 line stays empty. (The
**Auto** page still makes five-clip Shorts.)

**Royalty-free music.** Put tracks (`.mp3`, `.m4a`, `.wav`, `.ogg`, `.flac`)
in a `music` folder inside the Shorts Studio folder. The
[YouTube Audio Library](https://support.google.com/youtube/answer/3376882)
(YouTube Studio > Audio Library) is the safest source. If a track needs
attribution, save the credit text next to it under the same name
(`Song.mp3`, `Song.txt`) and it goes in the description. While the folder is
empty every clip keeps its own sound. A swapped clip loses its speech too
(the captions stay), so the speech channel is set to `original`.

**Claim check.** The weekly review lists Shorts YouTube removed for copyright
or blocked in some or all countries, and compares Shorts with and without the
music swap. YouTube's API does not show claims that only put ads on a Short.
Find those in YouTube Studio and record them, so their source channel is
skipped too:

```powershell
py -3.13 -m shorts_builder daily claim https://youtube.com/shorts/VIDEO_ID
py -3.13 -m shorts_builder daily claim --clear https://youtube.com/shorts/VIDEO_ID
```

## How a run works

1. Shorts rendered earlier but not yet uploaded are uploaded first.
2. Each source is listed; videos already used are left out
   (`.private\automation_history.json` remembers every video ever tried).
3. Videos are tried in turn until `videos_per_day` Shorts are made. Videos
   without replay data are skipped; failures are logged and not retried.
4. Each Short is uploaded as soon as it renders, titled with its Top 5 title
   plus `#shorts`. The description lists the five hooks and credits the
   source video and channel with a link.

Logs: `.private\logs\daily_YYYYMMDD.log`. The task runs while you are signed
in to Windows, wakes the PC from sleep, and starts as soon as possible if the
PC was off at the scheduled time.

## More channels on the same Google account

Besides the Top 5 channel, the run also posts to three extra channels, each
with its own niche. They use the same Google Cloud app, but each has its **own
sign-in, settings and history**, so nothing gets mixed up.

| Channel | What it posts | Format |
|---|---|---|
| `PhilosophicalFreeSpeech` | Motivational and philosophical speech clips (David Goggins, Jocko Willink, Jordan Peterson, Alan Watts, Eric Thomas, Ryan Holiday) | `speech`: the most replayed 25–58 s of the talk, cut on sentence ends, with a hook title, the speaker's name and word-by-word captions |
| `Core_P` | Funny streamer and podcast moments | `split`: the moment on top, our own **escape-the-rings** animation below (a ball bouncing in spinning rings, escaping through the gaps) |
| `Core_A` | Sports and gaming fails and clutch plays | `split`: the moment on top, our own **marble race** animation below (six marbles race down a peg board, the winners are tallied) |

The animations are drawn by code (`shorts_builder/rendering/sims.py`) with
their own bounce sounds, so none of them comes from a game or another video.
Andrew Tate is left out of the speech channel on purpose: YouTube banned him,
and reuploads of his content get strikes.

**Sign in each channel once.** Google shows the account picker and then the
channel picker every time. Pick the matching channel (brand account):

```powershell
py -3.13 -m shorts_builder daily auth --channel PhilosophicalFreeSpeech
py -3.13 -m shorts_builder daily auth --channel Core_P
py -3.13 -m shorts_builder daily auth --channel Core_A
py -3.13 -m shorts_builder daily channels      # who is signed in, format, Shorts per day
```

If the sign-in lands on a channel with a different name, it asks before
keeping it. A channel that is not signed in is skipped (the log says so),
so you can add them one at a time.

The scheduled task needs no change: `daily run` does the Top 5 channel and then
every signed-in extra channel. To try one channel without uploading:
`daily run --channel Core_P --no-upload --count 1`. `--main` runs only the
Top 5 channel.

**Settings per channel.** Each channel starts with 2 Shorts a day, posted
3 hours apart (`publish_interval_minutes: 180`). To change its sources,
count or anything else in the table above, run `daily init --channel Core_P`
and edit `channels\Core_P.json`. Extra keys:

| Key | Meaning |
|---|---|
| `format` | `top5`, `speech` or `split` |
| `animation` | For `split`: `ring_escape` or `marble_race` |
| `sources[].name` | For `speech`: the speaker name shown on screen |
| `enabled` | `false` skips the channel |

To add another channel, create `channels\<Name>.json` with at least
`format` and `sources`, then `daily auth --channel <Name>`.

Files: `channels\<Name>.json` (settings), `.private\channels\<Name>\youtube_token.json`
(sign-in) and `.private\channels\<Name>\automation_history.json`.

**Quota is shared.** All channels use the same Google Cloud project, so
together they get about 6 uploads a day (see below). Either lower
`videos_per_day` so the total fits, request more quota, or give a channel its
own Google Cloud project: create a second Desktop OAuth client there, set
`client_secret_file` in that channel's JSON to it and sign the channel in
again.

## YouTube limits to know about

- **Daily quota.** A new Google Cloud project gets 10,000 API units a day and
  each upload costs 1,600, so about **6 uploads a day**. Extra Shorts stay
  queued and go up on the next run. For 10 a day, request more quota with
  the YouTube API quota extension form in the Google Cloud console.
- **Private lock for unaudited apps.** YouTube may lock videos uploaded
  through an API project that has not passed its API compliance audit to
  *private*. If your uploads show up private, request the audit with the
  same form (it is free; Google reviews how the app uses the API).
- **Channel upload caps.** YouTube also limits uploads per channel per day,
  lower for new or unverified channels; verify your channel by phone.
- **Reused content.** Shorts made from other creators' videos can get
  copyright claims or strikes, and channels built mostly on unedited
  compilations can be refused for the Partner Program under the reused
  content policy. Use footage you have permission to use, and the credit
  line is no substitute for permission.
