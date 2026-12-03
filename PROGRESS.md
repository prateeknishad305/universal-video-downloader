# Progress

## 2026-12-02 - Native YouTube support

### Modules

| Module | What it does | State |
|---|---|---|
| `app/sources/youtube.py` | New. Recognises every YouTube link shape (watch, short, Shorts, live, embed, playlist, channel, @handle, music, no-cookie), builds a quality menu that names the codec families, expands a playlist or a channel into its videos, reads the title and the channel from the oEmbed endpoint and turns the raw extractor errors into instructions the user can act on | done |
| `app/ytdlp_client.py` | The analysis and the download of a YouTube link run through the new source. The source list honours a selector, an impersonation and extra options per candidate, and `youtube:<quality>` falls back from H.264 to VP9 to AV1 | done |
| `app/config.py` | `UVD_YOUTUBE_CLIENTS`, `UVD_YOUTUBE_SPONSORBLOCK` and `UVD_SUBTITLE_LANG` | done |
| `app/models.py`, `app/main.py`, `app/jobs.py` | `subtitle_lang` and `sponsorblock` travel with a job | done |
| `app/cli.py` | `--subtitle-lang` and `--sponsorblock` | done |
| `static/index.html`, `static/app.js` | A YouTube chip in the source bar, the views, the date and the chapter count on the result card, and a tick box that cuts the SponsorBlock segments | done |

### Endpoints

| Endpoint | Change |
|---|---|
| `POST /api/analyze` | A YouTube link is answered by the native source: a video with its codec families, a playlist or a channel as a list of videos |
| `POST /api/jobs` | `subtitle_lang` and `sponsorblock` are optional and default to the configured values |

### Fixes on this date

- The **"Audio only - original format"** option never kept the original
  codec. The job manager read the kind of the quality first and the id
  second, and the kind of that option is `audio`, so every download was
  converted to MP3. The id is read first now, and the track keeps its m4a or
  opus.
- The subtitles were always fetched in English. The language of
  `UVD_SUBTITLE_LANG` is used now, and a single download can ask for
  another one.

### What the native source adds

| | |
|---|---|
| Recognition | Every link shape is recognised before anything else happens, so a Shorts link or a channel link never reaches the generic engine |
| The menu | `1080p60` instead of `1080p`, with the codec families (`H.264 / VP9`), the frame rate and the HDR written into the hint |
| The download | H.264 is asked for first because it plays everywhere, then VP9, then AV1, then the plain quality selectors |
| The errors | "Sign in to confirm you're not a bot", a private video, a members-only video, an unavailable video and a missing quality each get their own explanation |
| The metadata | The views, the upload date, the chapter count and the availability are read and shown on the result card |

### Tests

- `tests/test_youtube.py` (new) - the recognition of every link shape, the
  quality menu, the format selectors, the playlist expansion, the oEmbed
  fallback, the errors and the wiring into the engine.
- `pytest tests -q` - 261 passed, 2 skipped.

### Live state from this machine

- The service answered `POST /api/analyze` with a YouTube link and reported
  the failure in the way a user can act on:
  *"YouTube asked this server to prove that it is not a bot. That check usually
  fails on a datacenter address. Export the cookies of a signed-in browser
  into a cookies.txt, point COOKIES_FILE at it (or set
  COOKIES_FROM_BROWSER=chrome) and try again. (link: Big Buck Bunny 60fps 4K
  - Official Blender Foundation Short Film)"*.
- The name in the brackets came from the oEmbed endpoint of YouTube, which
  answered without a session from this address.
- The extraction itself was **not** verified from this machine: the address
  of this sandbox is a datacenter address, and YouTube blocks the media
  extraction for every player client (`tv`, `ios`, `mweb`,
  `web_safari`, `tv_simply`, `web_embedded`) without the cookies of a
  signed-in browser. A residential address with cookies reaches the formats.
- The web UI was checked with a browser: the YouTube chip is in the source
  bar, the toast appears when it is pressed, and the result card shows the
  views, the date and the chapter count without a console error.
- A **channel** was expanded live: the @BlenderOfficial channel answered
  with 1218 videos, each with its duration and its thumbnail. The channel
  link on its own answers with the tabs of the channel (Videos, Live, Shorts),
  so the uploads tab is asked for.
- A **playlist** was expanded live: the PLbpi6ZahtOH6Blw3RGYpWkSByi_T7Rygb
  playlist answered with "Top Trending Videos of the Week" and 19 videos, each
  with its duration, its thumbnail and its channel.

### Notes

- The 1080p tiers and the 2160p tiers of YouTube are only offered to a
  signed-in viewer. `UVD_YOUTUBE_CLIENTS` picks the clients that reach
  them, and the cookies answer the rest.
- The SponsorBlock cut runs on the finished file, after the merge, so the
  picture and the sound stay in sync.

## 2026-11-30 - Telegram MP4 delivery, MTProto uploads and the Rare Toons button flow

### Modules

| Module | What it does | State |
|---|---|---|
| `app/media_convert.py` | New. `probe`, `to_mp4` (stream-copy remux, libx264 only when the codecs do not fit), `thumbnail_from_video` (320 px JPEG) and `thumbnail_from_image` | done |
| `app/telegram_mtproto.py` | New. A lazy Pyrogram client (`no_updates=True`) that uploads a local file as a streaming video of up to 2 GB | done |
| `app/telegram_bot.py` | The catalogue is reached through a button, the results arrive as poster cards with an `Episodes` button, and a finished file is remuxed into an MP4 with a thumbnail before it is sent | done |
| `app/sources/raretoon.py` | The catalogue search falls back to the WordPress featured image, so a series without a picture in its text still shows a poster | done |
| `app/config.py` | `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` for the MTProto uploader | done |

### Endpoints

| Endpoint | Change |
|---|---|
| `GET /api/catalogue/search` | Unchanged, the posters behind the Telegram cards come from the same posts |

### Fixes on this date

- The bot only knew the `/raretoon <title>` command. It now shows a
  `⭐ Rare Toons` button under `/start`; pressing it asks for a title and
  answers with one card per match (poster, episode count, `📺 Episodes`
  button). The button opens the episode list of that series.
- A finished `.mkv` went out as a document, which Telegram cannot play in the
  chat. It is remuxed into an MP4 now (the video stream is copied, not
  re-encoded) and sent with a frame of it as the thumbnail.
- The hosted Bot API stops at 50 MB, which is smaller than one episode. With
  Telegram application credentials the bot speaks MTProto and sends up to
  2 GB in one message. Without them it still falls back to the 45 MB parts.
- A failed status edit after a successful upload made the bot send the file
  a second time. The upload and the status edit are separate now.

### Live state from this machine

- A Rare Toons episode (`Black Clover` S01E01, 206463858 bytes) downloads,
  is remuxed into an MP4 of 217591949 bytes and a thumbnail of 6864 bytes.
- The upload over MTProto reached the chat as message 171: `video/mp4`,
  217591949 bytes, 1430 s, 1920x1080, `supports_streaming`, one thumbnail.
- The catalogue answered with real posters and a working episode list
  (51 episodes for `Black Clover` Season 01).
- The Bot API poller and the MTProto uploader ran side by side in one event
  loop without a `getUpdates` conflict.
- `pytest -q` - 222 passed, 2 skipped.

### Deployment

| Service | What | State |
|---|---|---|
| `universal-video-downloader` (`srv-dc4jmic9v7es73f7u1dg`) | The web app and the Telegram bot, deployed from the `main` branch | live, commit `31d4bd1` |
| `chromium-remote-api-2` (`srv-dc5a6uui0phs73d0ibcg`) | The browser the downloader borrows for the pages that need JavaScript | live, wired through `UVD_REMOTE_BROWSER_URL` |
| `etherealproxyfetch` (`srv-dc5uasdg1s2s73civ09g`) | The exit list the blocked hosts are read through | live, wired through `UVD_PROXY_FETCH_URL` |

The environment variables of the service: `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_ALLOWED_CHATS`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`,
`UVD_REMOTE_BROWSER_URL`, `UVD_PROXY_FETCH_URL` and `UVD_PROXY_FETCH_TOKEN`.
`GET /api/health` reports `telegram: true` and `telegram_mtproto: true`.

## 2026-11-28 - Rare Toons catalogue, Telegram fix and UI polish

### Modules

| Module | What it does | State |
|---|---|---|
| `app/sources/raretoon.py` | Reads the rareanimes.foo catalogue through the WordPress REST API, parses info block, episodes, variants and links, and builds the virtual episode URLs | done |
| `app/sources/raretoon_hosts.py` | Resolves Argon (real quality files), HubCloud (signed R2 URL), Pixeldrain, GoFile, MEGA and direct files | done |
| `app/ytdlp_client.py` | The source loop now covers raretoon, and `raretoon:<variant>:<host>[:<quality>]` selectors download through the shared engine | done |
| `app/telegram_bot.py` | Pasted links work without a command, the job id and a cancel button show up, the progress updates every second, `.mkv` goes out as a document, `/raretoon` searches the catalogue | done |
| `app/main.py` | `GET /api/catalogue/search`, the single page app is served with cache busting asset names | done |
| `static/index.html`, `static/app.js`, `static/styles.css` | Source buttons (RareToon / ToonWorld / MultiMovies), quality chips with sizes, emoji status, a catalogue modal, faster progress animation | done |

### Endpoints

| Endpoint | Change |
|---|---|
| `GET /api/catalogue/search` | Searches the Rare Toons catalogue (`?site=raretoon&q=…`) |
| `GET /` | Serves the page with versioned asset names, so no browser keeps an old `app.js` |
| `GET /app.js`, `GET /styles.css` | Sent with `no-cache`, the platform proxy would otherwise keep them for four hours |

### Fixes on this date

- The Telegram bot only answered `/download <link>`, a pasted link was
  ignored. Every message that carries a URL is handled now.
- The upload limit was checked against the Bot API limit of 50 MB, so a
  normal episode could never be sent. `TELEGRAM_API_BASE` points the bot at a
  self-hosted Bot API server (2 GB) and the message explains the limit when
  the file is too big.
- `.mkv` was sent with `reply_video`, which Telegram rejects. Video
  containers that Telegram accepts stay a video, everything else becomes a
  document.
- The progress was polled every two seconds and the job id was never shown,
  so `/cancel` could not be used. The message now shows the id, carries a
  cancel button and updates every second.
- The preview instance ran an old build with `API_TOKEN` set, so every call
  from the browser was answered with `401` and the UI showed a fetch error.
- The page is served with `no-cache` and versioned asset names, and a `401`
  now produces a readable hint instead of a bare fetch error.

### Live state from this machine

- A Rare Toons episode downloads end to end: `raretoon_live.mkv`, 205115497
  bytes, `ffprobe` reads it clean.
- The catalogue search answers with real series, the episode analysis lists
  the Argon quality tiers (1080p FHD, 720p HD, 360p SD) plus the HubCloud,
  Pixeldrain and MEGA mirrors.
- MultiMovies still works: `mm_regression2.mp4`, 198399318 bytes, `ffprobe`
  clean.
- `pytest -q` - 174 passed, 2 skipped.

## 2026-11-28 - toonworld ad shortener, session cookies and link cache

### Modules

| Module | What it does | State |
|---|---|---|
| `app/sources/http.py` | New `Session`: keeps its cookies, paces its requests and can keep a redirect instead of following it | done |
| `app/sources/toonworld.py` | Reads the interstitial through one paced session, hands the cookies of that session to the browser, walks the shortener and asks the archive again for the file | done |
| `app/sources/browser.py` | The session can take cookies (`set_cookies`) and read them again (`cookies_for`) | done |
| `app/sources/remote_browser.py` | The remote session writes the cookies through the page script | done |
| `app/sources/toonworld_hosts.py` | Host resolvers with the stored domain, a sibling domain fallback and a whole body check for a missing file | done |

### Endpoints

| Endpoint | Change |
|---|---|
| `GET /api/health` | Reports the browser profile that clears the verification of the ad shortener |
| `DELETE /api/jobs/{id}` | A running job is stopped, its partial files are removed and the job stays out of the history |
| `POST /api/jobs/{id}/cancel` | A cancel that arrives after the file was written removes that file |

### What the archive really does

- The id the interstitial prints is a **placeholder**: the archive mints a
  fresh random id for every request and every host rejects it.
- The real id sits behind the ad shortener of the interstitial. All four
  hosts and all four qualities of an episode share **one** shortener link, so
  clearing it once is enough for the whole episode.
- The archive answers a burst of requests with the page it shows for an
  unknown item, so the resolver paces its requests and repeats that answer.
- A visitor that comes back with the cookies of that session is redirected;
  when the redirect points at a host file, the file has been unlocked.

### Fixes on this date

- The interstitial is read over a session that keeps its cookies, so the
  browser can continue with the session the archive handed out instead of
  starting from scratch.
- The shortener is walked with a broader button search (buttons, links, role
  buttons, iframes) that never touches a verification widget and never opens
  a media file directly.
- A resolved link is kept on disk (`data/toonworld-links.json`, 12 h), so the
  next job of the same episode starts immediately.
- The local Chromium is shared by the whole process: the profile stays open,
  the clearance cookie survives and parallel jobs do not fight over the
  profile lock.
- The report of a blocked host names the browser profile, so the one step a
  person has to do (the Cloudflare checkbox of the shortener) is clear.

### Tests

- `tests/test_http_session.py` (new) - the cookies, the redirects and the
  pacing of the session.
- `tests/test_toonworld_resolution.py` - the unlocked file, the repeated
  request, the cookies of the browser and the link cache.
- `tests/test_toonworld_shortener.py` - the shortener steps with a real
  Chromium against a mock shortener.
- `pytest -q` - 147 passed, 2 skipped.

### Live state from this machine

- A toonworld episode ends with the exact reason per host: the placeholder is
  rejected by the host and the ad shortener asks for a Cloudflare
  verification, which is not clicked.
- A normal site still downloads end to end: a MultiMovies episode finished as
  198399318 bytes and `ffprobe` reads the file.

## 2026-11-27 - toonworld browser fallback, host domains and job cancel

### Modules

| Module | What it does | State |
|---|---|---|
| `app/sources/toonworld_hosts.py` | Host resolvers; every resolver now takes the domain the archive stored (`link.domain`) and falls back to the known domain | done |
| `app/sources/toonworld.py` | Host matching by name (`HubCloud`, `hubcloud.mov`, `https://hubcloud.mov/drive/`), id validation per host and the browser fallback | done |
| `app/jobs.py` | A deleted job stops its worker, is not written to the history again, and a late cancel removes the finished file | done |
| `app/ytdlp_client.py` | The post-processing step honours a cancel, and the cleanup catches `.part-Frag*`, `.ytdl`, `.temp.*` and `.f<id>.*` leftovers | done |

### Endpoints

| Endpoint | Change |
|---|---|
| `DELETE /api/jobs/{id}` | A running job is now stopped before it is forgotten; the partial files are removed and the job stays gone |
| `POST /api/jobs/{id}/cancel` | A cancel that arrives after the file was written removes that file instead of leaving it behind |

### Fixes on this date

- The host of a browser found link is matched by name, so `hubcloud.mov` and
  `https://hubcloud.mov/drive/` resolve to the same resolver. Before this the
  browser fallback rejected its own result and the job ended with an error.
- The browser fallback is now used whenever the direct route fails: no file id
  on the redirect page, a placeholder id the host rejects, or a link that does
  not serve a file.
- The resolvers use the domain the archive stored instead of a hard coded one,
  so a host that moved keeps working.
- A MEGA id without its decryption key is reported as an incomplete link
  instead of a generic HTTP error, and a FilePress id that is not a 24
  character hexadecimal object id is named as such.
- A deleted job keeps no worker behind: the download thread stops, the
  `.part` file disappears and the job does not come back through the history.

### Tests

- `tests/test_jobs_cancel.py` (new) locks the cancel and delete behaviour in
  place: the worker stops, the partial files are removed, a late cancel
  deletes the finished file and a removed job stays out of the history.
- `tests/test_toonworld.py` covers the host matching, the id validation and
  the browser fallback for a missing, a placeholder and a working file id.
- The whole suite is green: 111 passed, 2 skipped.

### Live state from this machine

- A 1 GB job was deleted while it was downloading: the job answered `404`
  right after the delete, the partial file was removed and no new bytes
  arrived.
- The browser fallback was verified end to end against a local HTTPS server
  that mimics the archive, the shortener and the file host: Chromium rendered
  the interstitial, followed the shortener, picked up the host link and the
  resolver returned the media URL.
- Against the live site the shortener still shows a Cloudflare checkbox that
  does not clear on its own, so the job ends with that reason. The stored ids
  are dead on the hosts as well (`HubCloud` answers `404`, Filepress answers
  `Invaild File ID`), which is why the browser route is the only way to the
  real link.

## 2026-11-27 - Render hosting, cold start and memory ceiling

The service is now shaped for a 512 MB Render instance: it boots in about
0.7 s, answers the health check without a token and stays around 110 MB of
RAM while a download runs. The upstream work (multimovies, embed resolvers)
was merged into the local toonworld branch, so both features are in one tree.

### Modules

| Module | What it does | State |
| --- | --- | --- |
| `app/config.py` | Render block, browser switch, file size cap, history limit, free disk guard, ffmpeg thread cap, `curl_cffi` detection | done |
| `app/ytdlp_client.py` | Lazy yt-dlp import, `cachedir: False`, `max_filesize`, ffmpeg thread args, MEGA failover, placeholder check | done |
| `app/main.py` | Public `/api/health`, lazy Telegram import, version from `importlib.metadata` | done |
| `app/jobs.py` | `_trim_jobs()` keeps the job list bounded, `_disk_space_problem()` guards new downloads | done |
| `app/sources/browser.py` | Browser route can be switched off with `UVD_BROWSER_ENABLED=0` | done |
| `app/storage.py` | pymongo is imported only when a Mongo URI is set | done |
| `Dockerfile` | Slim image, optional Chromium build, memory friendly environment, non-root user, health check | done |
| `render.yaml` | Blueprint: docker runtime, `/api/health`, 10 GB `/data` disk, generated `API_TOKEN` | done |
| `Procfile` | `uvicorn` with `--proxy-headers` and a keep-alive timeout | done |
| `requirements-browser.txt` | Playwright, kept out of the core requirements | done |
| `run.sh` | Installs the browser requirements only when the browser route is on | done |
| `app/jobs.py` | `_disk_free_mb()`, a size aware `_disk_space_problem()` and a guard that stops a download when the disk fills up | done |

### Endpoints

| Endpoint | Method | Answer | State |
| --- | --- | --- | --- |
| `/api/health` | GET | Public on Render; version, ffmpeg, browser, `max_file_mb`, `free_disk_mb`, `render` | done |
| `/api/sites` | GET | The supported sites, token protected outside of health | done |
| `/api/jobs` | POST | A download job, size capped by `UVD_MAX_FILE_MB` | done |
| `/api/jobs/{job_id}` | GET | One job, `UVD_MAX_HISTORY_JOBS` keeps the list short | done |
| `/api/jobs/{job_id}/file` | GET | The finished file | done |

### Settings

| Variable | Meaning |
| --- | --- |
| `UVD_BROWSER_ENABLED` | `0` keeps Chromium out of the process |
| `UVD_MAX_FILE_MB` | Largest file yt-dlp may fetch, `0` means no limit |
| `UVD_MAX_HISTORY_JOBS` | How many finished jobs stay in memory |
| `UVD_MIN_FREE_DISK_MB` | Free space that has to remain before a download starts |
| `UVD_FFMPEG_THREADS` | Threads ffmpeg may use while merging |

### Tests

- `pytest -q` - 99 passed, 2 skipped (also green without Playwright installed).
- `merge_threads_test.py` - ffmpeg still merges a video and an audio stream
  with `-threads 2`: the result holds one `h264` video and one `aac` audio
  stream.
- Two new tests in `tests/test_api.py` cover the disk guard: a download that
  is refused when the disk is nearly full and a download that stops when the
  disk fills up while it runs.

### Live state from this machine

- A Render-like run (`RENDER=1`, one worker, browser off) answered
  `/api/health` without a token, listed 1751 sites with the token and finished
  a download of 5485935 bytes that `ffprobe` reads as 10.24 seconds.
- The peak memory of that run was 109 MB, the import of the app 0.661 s with
  yt-dlp, Telegram and pymongo still unimported.
- A 1 GiB file (1073741824 bytes) was downloaded through `/api/jobs` in 401
  seconds. The server stayed at 104 MB and peaked at 112 MB, so the size of
  the file costs disk and time, not memory.
- Docker is not installed in this box, so the image was reviewed by hand and
  not built here.
- `render.yaml` was checked against the official Render blueprint schema
  (`https://render.com/schema/render.yaml.json`) and validates.

### Big movies

- `UVD_MAX_FILE_MB=2048` caps a download at 2 GB; yt-dlp aborts a bigger file
  when the host announces its size.
- A merge of a separate video and audio stream needs about twice the size of
  the movie on the disk while it runs.
- The disk guard refuses a download when less than `UVD_MIN_FREE_DISK_MB` is
  free and stops a running download when the disk fills up, instead of ending
  in a half written file.

## 2026-11-26 - toonworld4all.me download path

The native toonworld support was rebuilt around the way the archive actually
works: every file link is an encrypted redirect token that opens an
interstitial page, that page names the host and the file id, and the real
files are guarded by an ad shortener. Each host now has its own resolver and
the download refuses to hand over a placeholder file.

### Modules

| Module | What it does | State |
| --- | --- | --- |
| `app/sources/toonworld.py` | Season and episode pages, the interstitial (`link.domain`, `link.hidden`, `destination`), the browser route through the shortener, the resolution pipeline | done |
| `app/sources/toonworld_hosts.py` | Filepress (`/api/file/get`), GDFlix (Google Drive link), HubCloud (challenge + `api/downloader.php`), MEGA and AppDrive resolvers | done |
| `app/sources/mega.py` | MEGA API client, file key decoding, AES-128-CTR decryption (`cryptography` or `openssl`) | done |
| `app/sources/browser.py` | Chromium session (Playwright) with a persistent profile, one driver per thread, shared lock | done |
| `app/sources/http.py` | HTTP helper with Chrome impersonation | done |
| `app/ytdlp_client.py` | Host failover, MEGA download, placeholder check of the finished file, structured yt-dlp impersonation target | done |
| `app/config.py` | Browser and placeholder settings | done |

### Endpoints

| Endpoint | Method | Answer | State |
| --- | --- | --- | --- |
| `/api/health` | GET | The state of the service, the tools it found, the Chromium build | done |
| `/api/sites` | GET | The sites that can be downloaded | done |
| `/api/analyze` | POST | The qualities of a link, with the hosts of every tier | done |
| `/api/jobs` | POST | A download job | done |
| `/api/jobs/batch` | POST | Several download jobs | done |
| `/api/jobs` | GET | The running and finished jobs | done |
| `/api/history` | GET | The job history | done |
| `/api/jobs/{job_id}` | GET | One job | done |
| `/api/jobs/{job_id}/events` | GET | The progress of a job (SSE) | done |
| `/api/jobs/{job_id}/cancel` | POST | Stops a running job | done |
| `/api/jobs/{job_id}` | DELETE | Removes a finished job | done |
| `/api/clear-finished` | POST | Removes every finished job | done |
| `/api/jobs/{job_id}/file` | GET | The finished file | done |

### Settings

| Variable | Meaning |
| --- | --- |
| `UVD_BROWSER_EXECUTABLE` | Path of the Chromium build |
| `UVD_BROWSER_HEADLESS` | `1` runs the browser without a window |
| `UVD_BROWSER_PROFILE` | Directory that keeps the cookies of a challenge |
| `UVD_BROWSER_TIMEOUT_MS` | How long the browser waits for a page |
| `UVD_MIN_MEDIA_BYTES` | Size below which a file counts as a placeholder |

### Tests

- `tests/test_toonworld.py` - the pages, the tokens and the host checks.
- `tests/test_toonworld_hosts.py` - the five host resolvers.
- `tests/test_toonworld_resolution.py` - the resolution pipeline, the
  placeholder check and the impersonation target.
- `pytest -q` - 85 passed, 2 skipped.

### Live state from this machine

- The archive stores placeholder ids: every host answers "the file does not
  exist" for them.
- The real links sit behind the ad shortener of the interstitial. The browser
  route opens it and waits for the page to verify itself; the verification is
  never clicked. On this network the shortener shows a Cloudflare checkbox
  that never clears on its own, so the job ends with that reason instead of a
  broken file.
- A toonworld job now ends with the exact reason per host and no file is
  written.
- A normal site still downloads end to end: `sample-10s.mp4` finished as
  5485935 bytes and `ffprobe` reads 10.24 seconds of video.
- MEGA refuses API requests from this network (it answers `-2` for every
  command), so the MEGA resolver reports that instead of failing silently.

### Fixes on this date

- yt-dlp needs a structured impersonation target when it is used as a library;
  a plain string crashed every host attempt with `AssertionError`. The target
  is now built with `ImpersonateTarget.from_str`.
- The finished file is checked against the size the archive announced, so a
  truncated host answer cannot pass as the episode.

## 2026-11-28 - merge with the upstream tree and push

### Merge

- The branch was rebased onto the new `origin/main` (`688b49b`). The only
  conflicts were `README.md` and `app/sources/toonworld.py`.
- `app/sources/toonworld.py` keeps the local resolver (browser route, paced
  archive session, two pass resolution, link cache) and takes the upstream
  redirect token links with `_REDIRECT_HREF_RE` as a fallback of
  `probe_show`.
- `README.md` keeps the upstream text (hosting on Render, browser
  requirements, the full settings table) and adds the Rare Toons, the
  catalogue route and the Telegram notes on top.
- `app/jobs.py` now has both trims: the upstream `_trim_jobs` bounds the
  whole queue, the local `_prune_finished` bounds the finished jobs, the
  disk guard and the cancel/delete behaviour stay as they are.

### Endpoints

- `GET /api/catalogue/search?site=raretoon&q=<title>` - the Rare Toons
  catalogue, it answers 400 for an unknown site and an empty list for an
  empty query.

### Modules

- `app/sources/raretoon.py` - the catalogue reader, the episode parser and
  the host independent quality list.
- `app/sources/raretoon_hosts.py` - the Argon, HubCloud, Pixeldrain, GoFile,
  MEGA and direct host resolvers with a per host fallback.
- `app/sources/remote_browser.py` - the remote Chromium service that is used
  when the host has no local browser.
- `app/telegram_bot.py` - the pasted link flow, the job id with the cancel
  button, the catalogue search and the document upload for matroska files.

### Tests

- `pytest tests -q` - 174 passed, 2 skipped.
- `compileall app` and `node --check static/app.js` are clean.

### Live state from this machine

- The Rare Toons catalogue answered live on port 8010, the Black Clover
  episode finished as 205115497 bytes (`ffprobe` reads 1430 seconds of
  matroska). Argon and HubCloud answered 403 on that run, the Pixeldrain
  fallback delivered the file.
- `probe_show` on a toonworld season page answered live with 18 episodes.
- The branch was pushed to `origin/main` as `952bd25`.

## 2026-11-28 - Telegram uploads for files above 50 MB

### Modules

- `app/fileparts.py` - cuts a finished download into raw byte parts
  (`plan_parts`, `split_file`, `part_names`), builds the one line `cat`
  command and the `merge.sh` script and removes the parts afterwards.
- `app/telegram_bot.py` - a file that does not fit into the upload limit is
  sent as parts: ten parts per album, the first part carries the caption with
  the merge command, a small `merge.sh` document follows the parts.

### Tests

- `tests/test_fileparts.py` - the plan, the names, the split and the merge
  script (the script is really executed and the file is compared byte by
  byte).
- `tests/test_telegram_flow.py` - the bot sends the parts as a media group,
  prints the merge command and deletes the parts after the upload.
- `pytest tests -q` - 186 passed, 2 skipped.

### Live state from this machine

- A real 205115497 byte episode was cut into four parts of 49 MB, the merge
  script joined them again and `ffprobe` read 1430.121 seconds of matroska
  from the merged file - the same size and duration as the download.
- The aborted 1 GB test downloads and the media files of the earlier live
  checks were removed, the disk went from 807 MB free to 4.5 GB free.

### Notes

- The cloud Bot API allows 50 MB per upload, a local Bot API server allows
  2000 MB. The split is the fallback for the cloud server, a local server
  (`TELEGRAM_API_BASE`) sends the file in one message.

### Fix on this date

- The parts of a split upload were handed to `InputMediaDocument` as a plain
  path. The Bot API reads such a value as an URL and answers with an
  "unsupported protocol" error, because nothing was attached to the request.
  The parts are now opened and sent as `InputFile`, so they travel as a real
  multipart upload. The album holds four parts, a bigger request is avoided
  that way.
- An `InputFile` without `attach=True` has no `attach_uri`, so the JSON of the
  album lost its `media` field and Telegram answered "Can't parse inputmedia:
  media not found". The parts are attached now, the JSON carries
  `media: attach://<id>` and the file travels in the same multipart request.

### Fix on this date

- The parts of a split upload travelled as one album, so four parts of 49 MB
  became a multipart body of about 196 MB and the Bot API answered "Request
  Entity Too Large". Every part is sent as its own request now, 45 MB each,
  and the first part carries the merge command while the others are numbered.

## 2026-11-29 - live exit list for the hosts that block the page

### Modules

| Module | What it does | State |
|---|---|---|
| `app/sources/proxies.py` | Reads the live exit list (`host:port:user:password`), turns the lines into proxy URLs, keeps the exit that reaches a host and retries a blocked page through it | done |
| `app/sources/http.py` | `fetch()` and `Session.request()` take a `proxy` argument now | done |
| `app/sources/toonworld.py` | The archive pages are read through the exit fallback | done |
| `app/config.py` | `PROXY_FETCH_URL` (`UVD_PROXY_FETCH_URL`) and `PROXY_TRIES` (`UVD_PROXY_TRIES`) | done |

### Endpoints

| Endpoint | Change |
|---|---|
| none | The fallback is inside the extractor, no new route was needed |

### Tests

- `tests/test_proxies.py` - the line formats, the credentials encoding, the
  block recognition, the fallback and the masked log output.
- `pytest tests -q` - 198 passed, 2 skipped.

### Live state from this machine

- The live list `https://etherealproxyfetch.onrender.com/live.txt` answered
  with 269 lines, 270 proxy URLs were parsed out of them (all `http` on port
  8081 with credentials).
- The archive page `https://archive.toonworld4all.me/episode/naruto-shippuden-1x373`
  was read through an exit: the second exit answered with `200` and 33599
  bytes, the first one timed out.

### Notes

- The list is the feed of the `resi-fetcher` service (the `etherealproxyfetch`
  Render blueprint). The address of the feed can be changed with
  `UVD_PROXY_FETCH_URL`, an empty value turns the fallback off.
- A direct answer is always tried first, an exit is only used when the answer
  looks like a block (`403`, `429`, `503` or a Cloudflare marker).
- The credentials of an exit never reach the log.

## 2026-11-29 - the exit list that is served and read

### Modules

| Module | What it does | State |
|---|---|---|
| `app/sources/proxies.py` | Reads several exit lists, pools their exits, and keeps the one that reaches a host | done |
| `app/config.py` | `PROXY_FETCH_URL` now holds two lists (the validated one first, the plain one as the fallback) and `PROXY_FETCH_TOKEN` (`UVD_PROXY_FETCH_TOKEN`) carries the bearer token | done |

### Endpoints

| Endpoint | Change |
|---|---|
| none | The fallback is inside the extractor, no new route was needed |

### Fixes on this date

- The credentials of an exit were percent-encoded a second time when the line
  was turned into a URL, so a list that hands over an encoded credential
  (`user%3D%3D`) was sent to the proxy as `user%253D%253D`. The proxy then
  answered `407 Proxy Authentication Required`. The credentials are decoded
  once and encoded once now, and the same line always gives the same URL.
- The first feed answered with `401` when the token was not set and the whole
  fallback was skipped. A list that answers with an error is skipped and the
  next one is used, so one list being closed does not turn the feature off.
- A part that died halfway through its body ended the whole upload. The
  transport reports `Too little data for declared Content-Length` and the
  upload was over. The part is sent again with a fresh handle now, up to
  three times.

### Tests

- `tests/test_proxies.py` - the line formats, the credentials encoding (once,
  not twice), the block recognition, the fallback, the token and the masked
  log output.
- `tests/test_telegram_bot.py` - a part that dies on the way is sent again,
  and a part that keeps failing gives up after three attempts.
- `pytest tests -q` - 206 passed, 2 skipped.

### Live state from this machine

- The validated list `https://etherealproxyfetch-cka2.onrender.com/live.txt`
  answered with 99 lines, 97 of them with credentials. The plain list
  answered with 269 lines. Pooled: 368 exits.
- The archive page `https://archive.toonworld4all.me/episode/naruto-shippuden-1x373`
  was read through an exit of the validated list: `200`, 33599 bytes.
- `https://www.rareanimes.foo/` was read through the same exit: `200`,
  144341 bytes.
- A real episode of 205,115,497 bytes was split into 5 parts and all of them
  went to the Telegram chat `8944516481`, together with the merge script.

### Notes

- The first list needs the bearer token of `UVD_PROXY_FETCH_TOKEN`. It is
  asked for by the Render blueprint (`sync: false`), so it is not in the
  repository.
- The token is sent to every list. The plain list ignores it.


## 2026-11-29 - a certificate that names another host

A host served its file from a CDN whose certificate is issued for a
different name -- `c8a60d7267.mjedge.net` is covered by a certificate for
`*.cdn77.org`, `*.cdn77-ssl.net` and `*.download.cdn77.com`, and nothing
else -- so yt-dlp refused the file with `CERTIFICATE_VERIFY_FAILED` before a
single byte of the episode arrived. The file is there and the CDN serves it;
only the name on the certificate does not match.

A download that fails that way is now retried once without the certificate
check, which is yt-dlp's own remedy for the problem. The retry is logged, and
it only happens for a certificate error -- every other failure still fails the
host at once.

Verified with the real library against a host with a bad certificate: with
the check the error is `CERTIFICATE_VERIFY_FAILED`; without it the request
gets through and the only complaint left is that the page holds no media.

`tests/test_api.py` - the mismatch is recognised, the download is retried
once with the check off, and a failure for any other reason is not retried.
`pytest tests -q` - 209 passed, 2 skipped.

## 2026-11-29 - the SOCKS5 exits are dialled with remote DNS

The exit list now carries SOCKS5 endpoints as `socks5://host:port`, and the
client asked the name to be looked up there rather than here, so the exit
answers with the address it can actually reach. The list of the proxy pool
that lives beside this file -- `https://etherealproxyfetch-cka2.onrender.com/live.txt`
-- holds 110 lines, 7 of them SOCKS5 endpoints, and one residential exit:
an Airtel address in India, which answered the archive with `200` and 144341
bytes.

`tests/test_proxies.py` - a SOCKS5 endpoint in a JSON feed comes back as
`socks5h`. `pytest tests -q` - 209 passed, 2 skipped.

## 2026-11-29 - the episode lands on disk with the right name

A host that hands over a bare file link leaves yt-dlp without a container to
name the file after, and the episode landed on disk as
`episode.unknown_video`. The bytes were fine -- ffprobe read them, 1080p HEVC
in a Matroska container -- but the name was not: the merge script would have
told the user to `cat` a file called `.unknown_video`, and the upload would
have gone out as a document instead of a video.

The container is now read with ffprobe and the file is given the extension it
actually has. A file that already carries a media extension is left alone,
and so is one ffprobe cannot read.

Verified on a real episode downloaded through a residential exit: the file
came down as `episode.unknown_video` (212,364,389 bytes, 1386 seconds,
1920x1080 HEVC) and is now `episode.mkv`.

`tests/test_api.py` - three cases for the rename. `pytest tests -q` - 212
passed, 2 skipped.
