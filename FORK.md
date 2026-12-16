# namer fork (ferengi82/namer) vs. upstream ThePornDatabase/namer

This file lists everything this fork changes compared with
[upstream namer](https://github.com/ThePornDatabase/namer). It is updated with every change to the fork.

Based on upstream **1.19.21** (merged 2026-12-06). Images: `ghcr.io/ferengi82/namer:latest`, built on every push to `main`.

## ThePornDB rate limiting

- **A rate limit that actually works.** Upstream passes `requests_per_period`/`period` to requests-ratelimiter, which
  silently drops them: what remains is a sliding 60/min with no short-window limit (30 requests went out within 10 ms),
  and the plain and the cached session each had their own limiter. The fork uses one limiter per process for both
  sessions; cache hits do not count.
- **Configurable** in `[namer]`: `requests_per_10_seconds` (default 2) and `requests_per_minute` (default 12), to stay
  under ThePornDB's 120/min per user and Cloudflare's 20 per 10 s per IP. A limit that can never bind is dropped
  (pyrate_limiter would otherwise refuse the rate list, and only at the first request).
- **Shared budget across instances (`rate_limit_file`):** every namer on a host naming the same file counts its
  requests there (`flock`, per host), so the limits hold for all of them together and a single busy instance may use
  all of it. A 429 seen by one pauses all of them for its `Retry-After`. If the file is unusable, an instance falls back
  to its own default limits instead of stopping.
- **Fewer requests:** `match()` asked for the same scene once per candidate; each address is now fetched once per file.
  404 answers are cached too.
- **Timeouts on every HTTP request** (connect 10 s, read 120 s). A request that never got an answer used to hang namer
  for days.
- `Server API error` log lines now show the HTTP status, method and URL.

## Stability and data safety

- **Directories with several movies are never processed.** namer treats a folder as one scene, keeps the largest video
  and deletes the folder; with `del_other_files` every other video in it is gone (real packs lost hundreds of files this
  way). Such a folder stays in the watch dir, is not retried, and goes whole to the failed dir if found while
  processing (also from the web UI). Samples (named so, at most a quarter of the main movie) do not count.
- **No overwriting:** a move never replaces an existing file or folder of the same name; it picks `name (2).ext` etc.
  Files given the same target name used to overwrite each other.
- When the duplicate already in the destination is better, the new file is deleted and no longer tagged afterwards
  (that failed with `FileNotFoundError`).
- **Clean stop on SIGTERM:** upstream ignored SIGTERM, so `docker stop` killed namer after its grace period whatever it
  was writing (videos cut off while tagging). The fork finishes the file being processed and leaves the queue in the
  work dir; a file still being copied in stays in the watch dir. Use a long `stop_grace_period` (e.g. `15m`).
- **Leftovers in the work dir** go back to the watch dir at start. Upstream refused to start (exit 255, restart loop)
  while the work dir held files.
- **An exception while processing** left the file in the work dir until the next restart; it now goes to the failed
  dir and is retried with the others.
- **Retry is robust:** it deleted every log and then stopped at the first file that could not move. It now lists the
  files first, moves each on its own and reports how many failed.
- **Files still being copied:** `done_copying` really waits until size and mtime have been stable for 10 s (an open file
  tells nothing on Linux; half-written files were picked up).
- One symlink pointing out of the watch dir no longer ends the scan of the files waiting at start.
- The web server starts before the startup queueing, so the container is not "unhealthy" while thousands of waiting
  files are queued.
- A truncated log no longer breaks the failed page.

## Performance

- **Watch dir polling** every `watch_poll_seconds` (new, default 10, in `[watchdog]`) instead of every second; one scan
  of a watch dir with about 8,200 entries took 0.76 s.
- **Tagging:** mutagen moves the movie data in 16 MiB steps instead of 1 MiB when tags grow: about 59 s down to 14 s
  per file on network storage.
- **Failed page:** the values shown for each failed log and the ffprobe durations are cached per file until it changes
  (upstream decoded every jsonpickle log on each load and its `lru_cache` never hit), and the failed dir is read once in
  the background at start: 3–4 s per load with about 2,500 failed files, instead of 134 s cold and 17 s warm.
- `make_command` checks for a movie before parsing the name (the logs in the failed dir were parsed for nothing).

## Web UI

- **Video player for failed files:** a new `/api/v1/stream` blueprint serves mp4/m4v/webm directly with Range support
  and remuxes other formats on the fly through ffmpeg. Paths are checked strictly (traversal, absolute paths, symlink
  escapes rejected; only `target_extensions`).
- **Floating player window:** a draggable, resizable window instead of a Bootstrap modal, so the log and search-result
  windows stay open while a video plays; position and size are remembered.
- **Durations** in the failed list, on result cards and in the log details (`HH:MM:SS`, from the log, ffprobe as
  fallback). The local file duration is shown on each card and highlighted red when it differs from the scene by more
  than 2 s; failed rows are coloured green/red by whether the duration matches the best scene.
- **Instance name:** with the environment variable `NAMER_INSTANCE_NAME` set (e.g. to the container name), it is
  shown at the right end of the navigation bar and in the page title, to tell several instances apart.

## Configuration

- `retry_time` also accepts `disabled` and `weekly [DAY] HH:MM`; unknown syntax fails loudly at start.
- New keys, all with defaults, so existing configs keep working: `[namer]` `requests_per_10_seconds`,
  `requests_per_minute`, `rate_limit_file`; `[watchdog]` `watch_poll_seconds`.
- Environment variable `NAMER_INSTANCE_NAME` (optional): name shown in the web UI.

## Build / CI

- Images go to `ghcr.io/ferengi82/namer` (`docker_build.sh` with `IMAGE_REPO`/`PUSH_IMAGE`); the Dockerfile sets
  `CI=true` so pnpm installs without a TTY.
- The CI workflow can be started by hand; Codecov is skipped without a token.
- `sync-upstream.yml` pulls upstream automatically, but GitHub has switched its schedule off since 2026-07; upstream is
  merged by hand for now.
