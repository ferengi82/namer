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
- **After a 429 without `Retry-After`** (ThePornDB sends none) namer waits 5, 10, 20, 40 and 60 s before it tries again,
  instead of 1, 2 and 4 s, after which the search was given up and the movie could end up among the failed ones.
- **Fewer requests:** `match()` asked for the same scene once per candidate; each address is now fetched once per file.
  404 answers are cached too. When a scene has the phash, site, date and title of the movie, it is not searched by name.
- **New movies first:** a retry queues all failed movies, at some ten requests each thousands of them take hours. New ones
  no longer wait behind them.
- **Retry by name:** movies of one site share some searches. One after the other they get the answers from the cache, some
  14% fewer requests (about 1.5 hours for 6,000 movies).
- **Long queues:** for each new movie the paths of all waiting ones were looked up again, 2,000 movies took 96 seconds to
  queue and 9,700 about 40 minutes at full load. Now they are looked up once.
- **Timeouts on every HTTP request** (connect 10 s, read 120 s). A request that never got an answer used to hang namer
  for days.
- `Server API error` log lines now show the HTTP status, method and URL.
- Results that do not fit at all are no longer logged (`Match was 0.00`): two thirds of the lines of a real log.

## Stability and data safety

- A performer or tag without a name at ThePornDB no longer stops the naming of a movie that was found.
- **Rights and owner** (`update_permissions_ownership`) are set for what namer moves and creates, and for nothing else. A
  movie that came in a folder set them for every file of its studio in the library, up to 1.8 s each time, and a new
  studio folder created for a single file got none: it stayed with the user namer runs as.
- **Directories with several movies are never processed.** namer treats a folder as one scene, keeps the largest video
  and deletes the folder; with `del_other_files` every other video in it is gone (real packs lost hundreds of files this
  way). Such a folder stays in the watch dir, is not retried, and goes whole to the failed dir if found while
  processing (also from the web UI). Samples (named so, at most a quarter of the main movie) do not count.
- **No overwriting:** a move never replaces an existing file or folder of the same name; it picks `name (2).ext` etc.
  Files given the same target name used to overwrite each other.
- When the duplicate already in the destination is better, the new file is deleted and no longer tagged afterwards
  (that failed with `FileNotFoundError`).
- **The wrong duplicate was deleted:** with `preserve_duplicates = False` the copies were ranked by exact duration
  first, so a 1080p copy a few milliseconds longer beat a 2160p one, which was then deleted; mkv/webm copies had no
  duration at all and always lost. Durations within 2 s now count as equal (resolution, then codec decide), and the
  container's duration stands in for a missing stream duration.
- **Other scenes of the same name were deleted:** scenes at ThePornDB may share site, date and title (the parts of a
  movie; 726 such names with different runtimes among 64,000 scenes looked at). With `preserve_duplicates = False` only
  the longest was kept, the others were deleted as if cut off. Now only movies of the same runtime (2 s) are duplicates.
  Before one is deleted their phashes are compared as well: two parts of a movie may have the same runtime. The phash of
  a finished movie is stored for that, so no screenshots are needed; for one assigned by hand it comes from the database.
- **Cast in the mp4 tags:** names, studio and url went unescaped into the iTunMOVI plist; an `&` (`Tom & Jerry`, any
  url with a query) made it invalid and players showed no cast.
- **Clean stop on SIGTERM:** upstream ignored SIGTERM, so `docker stop` killed namer after its grace period whatever it
  was writing (videos cut off while tagging). The fork finishes the file being processed and leaves the queue in the
  work dir; a file still being copied in stays in the watch dir. Use a long `stop_grace_period` (e.g. `15m`).
- **Leftovers in the work dir** go back to the watch dir at start. Upstream refused to start (exit 255, restart loop)
  while the work dir held files.
- **Windows:** namer did not start there any more, since the shared rate limit imports `fcntl`. Without file locks
  `rate_limit_file` now falls back to counting alone.
- **An exception while processing** left the file in the work dir until the next restart; it now goes to the failed
  dir and is retried with the others.
- **Retry is robust:** it deleted every log and then stopped at the first file that could not move. It now lists the
  files first, moves each on its own and reports how many failed.
- **Folders still being copied:** a folder was moved to the work dir as soon as its first movie was complete. rsync could
  not finish the others of a pack then (they stay behind as `.movie.mp4.a1B2c3`), and the pack passed for a single movie,
  whose other files `del_other_files` deletes. namer now waits until nothing in the folder changes any more, without
  holding up other movies, and a movie rsync did not finish counts as one of a pack.
- **Files still being copied:** `done_copying` really waits until size and mtime have been stable for 10 s (an open file
  tells nothing on Linux; half-written files were picked up).
- One symlink pointing out of the watch dir no longer ends the scan of the files waiting at start.
- The web server starts before the startup queueing, so the container is not "unhealthy" while thousands of waiting
  files are queued.
- A truncated log no longer breaks the failed page.
- **Four paused videos blocked the web ui**, and the health check with it: each keeps a thread of the web server, which
  had four. It has 32 now, and ends them when it is stopped.
- **`max_desired_resolutions` depended on the order of the copies:** a copy above the limit was kept if it was the first
  one looked at, and the one within the limit deleted. Now the limit holds in any order, but a damaged or cut off copy
  never replaces a whole one.
- **Incomplete scenes of ThePornDB** (no site, a new type, empty lists): one of them made the whole search fail, and the
  movie with it. It is left out now, the other results are used.
- **One movie no longer ends a `-m` run:** an exception (a damaged movie, or with `-i` a release's text file named like the
  movie) left all the movies after it unprocessed. Such `.nfo` files are now skipped with a warning, and xml files in
  another encoding than utf-8 are read.
- **Control characters in texts of ThePornDB** made the written `.nfo`, and the cast in the mp4 tags, unreadable as a
  whole; they are left out. Reading an `.nfo` written by namer keeps its tags and source url, unknown ids stay empty
  (they were written as `None`).

## Video formats

- **Resolution and codecs of avi, mpeg-ts, mpg, flv and wmv** were never found: namer only looked at streams marked
  default, which these containers do not mark. Now the default stream, else the first one (cover images excluded),
  so `{resolution}` in names, the hd tag and the duplicate choice work for them too.
- **ffprobe output is read defensively:** a missing or `N/A` value (bit rate, duration, codec of an unknown stream,
  disposition) no longer throws the whole probe away; a file without a format duration takes its longest stream's.
- **Container conversion (`convert_container_to`)** compared `.mkv` with `mkv` and ran ffmpeg for every file, also
  for those already in the container; it now ignores case and a leading dot, never overwrites a file of the target
  name, keeps every audio track (only the first was kept), converts text subtitles to mov_text for mp4, drops what an
  mp4 cannot hold, converts unsupported audio to aac, and re-encodes the video (x264) only when mp4 cannot hold its
  codec (flv1, wmv, msmpeg4 ...). Other targets re-encode as a last step too (RealVideo to mkv; vp9/opus for webm). Missing timestamps (avi, flv, mpeg) are generated. The same goes for the repair of
  damaged mp4 files before tagging, which also dropped every audio track but the first.
- **Default audio language:** when the wanted language was the first audio track, it was never made the default
  (position 0 counted as "not found"), and the position was taken from the global stream index, which is wrong as soon
  as a cover image or subtitle comes first. A failed rewrite no longer leaves its temp file behind.
- **Tagging of m4v** files (same container as mp4).
- **hevc and av1 in m4v:** ffmpeg's choice for `.m4v` takes neither, so converting to m4v re-encoded the movie to h264,
  and its default audio track could not be set. It is written as the mp4 it is.
- **Timecode tracks** of editing software can not be copied by ffmpeg: the default audio language of such an mp4 was
  never set. ffmpeg now writes the track anew.
- **Two-letter extensions** (`.ts`) parse; a literal `.` in a `name_parser` template no longer eats a letter of the
  extension. Default `target_extensions` now also lists m4v, wmv, webm, ts, m2ts, mts, mpg, mpeg, divx, 3gp, ogv, asf,
  f4v, vob, rm, rmvb, 3g2, qt, mk3d, ogm, mpe, m2t, tp, trp, mxf, wtv, dv.
- **Video player:** files are probed; mp4/webm with codecs browsers cannot decode (xvid, mpeg2 ...) are no longer
  served raw, nor is h264 in 10 bit, 4:2:2 or 4:4:4, and everything not playable is re-encoded to h264/aac on the fly instead of failing (wmv, flv, mpeg2,
  mpeg4 part 2). Cover images, subtitles and data streams no longer break the remux; browser-ready audio is copied
  instead of re-encoded; aac from mpeg-ts gets `aac_adtstoasc` (the stream was empty before).
- **phash 2-6 times as fast:** the built-in generator (`use_alt_phash_tool`) now makes bit by bit the same phashes as
  the videohashes tool and is the default. 10 minutes of 1080p: 1.7 s instead of 10 s on 32 cores, 6 s instead of 11 s
  on 4. An existing namer.cfg with `use_alt_phash_tool = False` keeps the old tool.
- **Movies that got lost or were never processed:**
  - Renaming in place with `preserve_duplicates = False` deleted a movie that had its right name already.
  - A directory with a small `sample.mp4` beside the `movie.mkv` was never processed (or the sample was taken).
  - After an error in an event, or when the watch dir was gone for a moment (network share), no new file was ever seen
    again until a restart. A time of change in the future blocked all files after it.
  - Other files (`cover.jpg`) of scenes sharing a directory replaced each other. A failed copy left half a movie.
  - Two equal rows in the phash database made every later lookup of the file fail.
- **Web interface:**
  - The failed and queue pages no longer break when a file is moved or deleted while they are built.
  - A phash search for a movie without a readable picture finds nothing. It showed any scenes of ThePornDB.
  - Deleting a movie in a folder deletes its log too, not the one of a movie with the same name outside of it.
  - The failed page with thousands of movies: the first look reads 8 movies at a time, not one after the other, later
    ones take less time on the server and in the browser.
  - A movie that could not be deleted or renamed stays in the list, with a message. Its row went away, the file did not.
  - A failed search, log or refresh says so, the progress bar stayed forever.
  - The preview plays vp8 in other containers than webm, and movies with mp3 sound below 16 kHz. It stayed empty.
  - The preview converts hevc, av1 and vp9 for browsers that do not decode them. They played the sound to a black picture.
    What has to be converted is at most 1080p: twice as fast for 4k, and a fifth of the data.
  - The preview plays the default sound track. It sent the first one, and nothing at all if their codecs differ.
  - hevc in the preview and in converted mp4 files is labeled `hvc1`: Safari, iPhones and Apple TV do not play `hev1`.
  - The column "Completed" stays empty for a movie without a log, it showed 1970.
- **Hash command:** `namer hash` of an unreadable movie says so and ends with 1, instead of a traceback.
- **Name templates:** `{all_performer-sites}` gives the names on the site, as `{performer-sites}` does, not the usual ones.
- **Configuration:** watchdog dirs may start with the same letters (`/media/watch` and `/media/watch_done`), and a
  dangling link in the work dir does not stop the start.
- **Site names** (parent, network) are kept for 30 days, they were asked for again after every start: up to 10 s per
  movie of waiting for the rate limit.
- **Metadata:**
  - An exact phash match was missed when a similar phash had the better name. Matches now always come first.
  - Names longer than the 255 bytes a file system takes (long titles, Japanese ones from 80 letters) are shortened, such
    movies went to the failed dir.
  - namer can read the .nfo files it writes. Posters in unusual colour modes are converted, damaged ones not kept.
- **Full disk:** a conversion that does not fit ends there, with the original kept. namer went on to re-encode the movie,
  and if that was small enough to fit it replaced the original.
- **Moves to another file system** that fail leave no half copied directory behind. The next start took it for a new
  movie. A log that can not be written does not stop the rest (posters, .nfo).
- **Stopped while converting** (docker stop): the half written mp4 is no longer taken for the movie after the next start,
  with the original as a file beside it. ffmpeg writes to a `.namer-part` file, which gets its name once it is complete.
- **Stopped while moving to another file system:** the half copied movie had its final name already. With
  `preserve_duplicates = False` the next run could take it for the better duplicate and delete the whole one. Copies now
  get their name once they are complete.
- **Stopped while tagging:** an mp4 with its index in front was destroyed if namer was killed while it made room for the
  tags, with no other copy left. The tagged movie is now written to a new file, which then replaces the old one. Without
  room for that on the disk it is tagged in place as before.
- **Unfinished files** (`.namer-part`) of a killed namer are deleted after the next start, once they have not changed for
  a minute. `namer_unfinished.json` in `database_path` names them, the destination is not searched.
- **File names:** `Site.22.01.03.mp4` has a date, `Site_2022_01_03_Title.mp4` is understood, impossible dates are ignored
  and `99` is 1999. ThePornDB is not asked the same twice for one movie, nor for nothing at all (it answers with its
  latest scenes, whose sites namer then asked for as well).
- **Settings:** `target_extensions` may be written with dots (`.mp4` ignored every mp4) and end with a comma (files without
  an extension were movies), `yes`, `on` and `1` are True. An unusable value is refused at the start, with its name.
- **Language of the sound:** `ger`, `deu` and `de` are the same. A file with several default tracks gets one, and the
  default track stays if it has the right language.
- **Phash of movies with an embedded poster:** the built-in generator took the poster for the movie, and found no phash.
  It is three to four times as fast as the videohashes tool (4k 30 -> 9 s, 1080p 17 -> 4 s, with the same phashes), and
  starts at most 16 processes, 8 for movies larger than 4k.
- **Phash of movies whose sound goes on after the picture:** the last screenshots were empty and there was no phash. The
  built-in generator then uses the length of the picture. Where it worked before, the phash is the same as before. It
  also helps out when the videohashes tool (`use_alt_phash_tool = False`) finds no phash.
- **Hashes of movies under 180 seconds** are not sent, ThePornDB refuses them.
- **One scene under several sites:** when ThePornDB lists a scene (same title, date and type) under several sites, all
  with the exact phash of the file, the site in the file name decides. Without exactly one such site it stays undecided.
- **Phash of an unrelated scene:** ThePornDB lists the phash of some movies under a second, unrelated scene, and nothing was
  decided. Now the scene whose site and title are in the file name is taken, unless the file name also fits another one.
- **Ignored formats are reported:** movies whose extension is missing in `target_extensions` (often in older configs: ts,
  webm, asf, vob) stayed in the watch dir without a word. The log now says so, once per extension. Beside a single mp4
  they were not counted as movies of a pack, and deleted with `del_other_files`. The same for a movie named just `.mp4`.
- **Dates anywhere in the name:** a date in front (`2020.01.18 - Title`), at the end, in brackets or with the day first
  (`23.05.2026`) was not found, its parts ended up in site and title (a search for the site "2020"). The same for a date
  followed by technical details only (`Site.Title.2009.10.04.720x540.SD`): all before it was taken for the site.
- **Titles with XXX** ('This Aint an XXX Parody It's A Midget Movie', 'Lex Steele XXX 10') were cut off there, as if the
  rest described the release. Now only if it does.
- **First names are no abbreviations:** 'Ana Foxxx - ...' was taken for the site AnalAngels. An abbreviation written like a
  name needs a date behind it.
- **The whole file name decides:** when site, date, title and runtime of the file are those of exactly one entry, it is
  chosen, also if the exact phash is at the entry of another site for the same scene (one of a preferred studio goes first).
  If the phash belongs to another title, or to another number of a series, the movie is left to the user.
- **The larger copy is kept** (`preserve_duplicates = False`) if runtime, resolution and codec are the same and it is more
  than 10% larger. The one that was there first was kept, 371 MB instead of 701.
- **Wrong phashes at ThePornDB:** anyone can send one, a movie of 912 seconds was named after a scene of 1980 with another
  cast. The phash alone does no longer do if the runtime of the entry is clearly another one (more than a minute and 10%) and
  its title is not in the file name.
- **Preferred studios** (`preferred_studios`, the most important one first; default: The Ass Factory, Jules Jordan, Manuel
  Ferrara, Analized, DTF Sluts, James Deen, Only Prince): of a scene that ThePornDB has at several studios (same title, exact phash or same date and runtime) the entry of
  the first studio in the list is chosen, whatever the file name and the runtime say. `none` switches it off.
- **Scenes entered twice** by one studio (same title and date, exact phash or the same runtime) no longer block each other.
  Without a known runtime and phash they are left to the user: many are different parts of one movie.
- **Nearly exact phash:** a movie without any match is assigned if exactly one scene has a phash that differs in 8 bits at
  most and the runtime of the file (2 seconds), and its title is in the file name. Such a choice is written to the log.
- **Runtime decides between several matches:** when several scenes match and the rules above do not decide, the only one with
  the runtime of the file (2 seconds tolerance) is taken. It stays undecided when several of them have that runtime, or when
  site, date and title in the file name are those of another match.
- **Scenes of one movie with the same name:** ThePornDB has many with one site, date and title (936 such groups in the logs of one
  user), they ended up as `Title`, `Title(1)`, `Title(2)`. After a movie is assigned its title is searched once more (one
  request); if the site has another scene of that title and date, performers and scene number follow the title in the file
  name: `Site - 2012-06-12 - Title - Performer [38769].mp4`. All other names stay as they were. With `preserve_duplicates` off
  a copy that got its name before is still recognized, by runtime and phash.
- **File names that are not read right** (`vrconk..Performer.-..Title..01.07.19..Oculus.6k`): of several scenes with the exact
  phash the only one whose site and title are anywhere in the file name is taken, if it has the runtime of the file and the
  titles of the others are far from the file name.
- **Movies downloaded again:** the phash of a movie already known by size and oshash is taken from the database, whatever
  its name (a quarter of all phash time in one real log). If it does not lead to a match, it is calculated anew.
- **Read errors:** when the disk or network share failed in the middle of a conversion, ffmpeg still reported success and
  the movie was replaced by its first part. The source is now kept.
- **Odd frame sizes:** movies with an odd width or height (641x361) can be re-encoded to mp4 and played in the browser.
- **phash of mpg, vob and ts:** ffmpeg finds no key picture before the one asked for in these containers and takes a later
  one, so the phash is not the one of the same movie as mp4 (24 of 26 real ones), or there is none. If it finds no match,
  the movie is searched for once more with the phash of the exact pictures. The one sent to ThePornDB stays the same.
- **phash with any ffmpeg:** the videohashes tool refused an installed ffmpeg built without certain options (Homebrew's
  on macOS) and tried to download one from an address that is gone, so there was never a phash. It now uses the
  installed one.
- **phash:** a movie where one of the screenshots fails gets no phash (and may still match by name) instead of
  going to the failed dir with an exception.

## Performance

- **Start with packs in the watch dir:** each folder with several movies is judged once, not for each of its movies, and
  pictures are told by their name alone: 59 packs with 1,300 movies and 15,000 pictures took 31 s, now 6 s.
- **Waiting for other files** (`extra_sleep_time`, with `del_other_files`): movies that arrive together wait together.
  Before, each waited its 30 seconds after the one before it, 56 movies for 28 minutes. A stop no longer waits for it.
- **Watch dir polling** every `watch_poll_seconds` (new, default 10, in `[watchdog]`) instead of every second; one scan
  of a watch dir with about 8,200 entries took 0.76 s. The time of creation is asked for new and changed files
  only, not for every file in each scan: some 37% less CPU time with 15,000 files in the watch dir.
- **Tagging without writing the movie again:** where the file system can share blocks (zfs with block cloning, btrfs, xfs,
  also through mergerfs), the tagged file takes over the blocks of the movie: 6 GB on zfs in 2-3 s instead of 56 s. For
  that the index is filled up to the next block, by up to 1 MiB on zfs. Elsewhere the movie is copied as before. Size
  and samples are compared before the movie is replaced.
- **Tagging:** mutagen moves the movie data in 16 MiB steps instead of 1 MiB when tags grow: about 59 s down to 14 s
  per file on network storage.
- **Failed page:** the values shown for each failed log and the ffprobe durations are cached per file until it changes
  (upstream decoded every jsonpickle log on each load and its `lru_cache` never hit), and the failed dir is read once in
  the background at start: 3–4 s per load with about 2,500 failed files, instead of 134 s cold and 17 s warm.
  The values are read from the JSON of the log without building all its objects: 13 instead of 100 s for the first look
  at 6,230 failed movies, and 1,024 decoded logs no longer stay in memory (100 instead of 252 MB).
  Every later look takes about 4 instead of 8 s: names are not parsed for a list, the logs are told from the movies by
  their names, and four files are asked for at the same time (each takes 0.1 ms on mergerfs).
  In the browser the list is there after 2 instead of 6 s: the layout of the rows not shown is not computed any more.
  With all columns switched on the file name had 72 pixels, now it gets the room the other columns do not need.
- `make_command` checks for a movie before parsing the name (the logs in the failed dir were parsed for nothing).
- **Site names** (parent and network of every search result, up to 25 per search, each a rate limited request) are
  kept per process; the requests cache forgot them after 10 minutes.
- **The poster** is downloaded once per movie instead of twice (mp4 tags and the poster file); the last 8 images are
  kept in memory.
- **Downloads** go straight to disk in 1 MiB steps (1 KiB before, and a whole trailer was held in memory), through a
  `.part` file, so an interrupted download no longer counts as done.

## Web UI

- **Video player for failed files:** a new `/api/v1/stream` blueprint serves mp4/m4v/webm directly with Range support
  and remuxes other formats on the fly through ffmpeg. Paths are checked strictly (traversal, absolute paths, symlink
  escapes rejected; only `target_extensions`).
- **Seeking in converted videos** (mkv, avi, wmv ...): the browser cannot seek in what ffmpeg converts on the fly, so
  the player shows its own position bar for them and restarts the stream at the chosen second.
- **Invisible characters and other spaces** in file names (zero width space, BOM, no-break space): they stayed in the
  title and were searched for, a no-break space was no separator. Removed, or read as a space, before the name is parsed
  and in the search by name; `source_file_name` keeps them.
- **En and em dashes as separators** (`Site – 2020-01-01 – Title`): site and title no longer keep them at their ends.
- **Windows, Python 3.13:** a file deleted a moment ago resolves to the long form `\\?\C:\...`; it no longer counts as
  outside the watch dir (logged as an error, and failed a test now and then).
- **ffmpeg 7 refused damaged movies' screenshots:** it ends with an error when more than 2/3 of the pictures it decoded
  to reach the one asked for were damaged ('Decode error rate ... exceeds maximum'), after it wrote that one. namer takes
  the picture written, the one ffmpeg 6 gives without an error. Three movies of the user had no phash in the container.
- **A screenshot that failed** while the others did not (up to 5 of the 25) is taken once more, alone: three large
  movies (8k, 4k) had no phash although they are readable. The warning names the last line ffmpeg wrote.
- **Failed page:** the columns PHash and OSHash are hidden at every start, whatever was saved; the column
  button shows them for the while.
- **Search by phash** on the failed page takes the exact pictures of a mpg or ts when the usual ones give none, as the
  automatic search does (H.264 in ts often has no key picture after the last screenshot).
- **Search by name** on the failed page shows the runtime of the file beside the one of the scene, as the search by phash
  does, and leaves the resolution (`4K`, `2160p`) out of what is searched for.
- **The player starts at once** when play is clicked, without sound. The browser's controls switch the sound on.
- **Floating player window:** a draggable, resizable window instead of a Bootstrap modal, so the log and search-result
  windows stay open while a video plays; position and size are remembered.
- **Durations** in the failed list, on result cards and in the log details (`HH:MM:SS`, from the log, ffprobe as
  fallback). The local file duration is shown on each card and highlighted red when it differs from the scene by more
  than 2 s; failed rows are coloured green/red by whether the duration matches the best scene.
- **Review page** (`/review`): 10, 20 or 50 failed movies per page, each with stills (`review_stills`, 8) beside the six
  most likely scenes of its log: close phash first, then the runtime, then the name. Scenes of the
  studio in the file name have a pale background, and up to three performers are shown below the cover, those named in the file name with a frame. Scenes are marked with a click, also
  "None of these" and "Delete", and submitted together; they take the same way as from the table. The marks are kept in
  the browser and dropped when the file is gone or replaced. The stills are taken when a page is opened, two movies at
  once, and kept in `database_path`/stills until the movie is gone. The list of the files is kept for a minute: reading
  it takes 5 s for 6,000 movies.
- **After an update** an open review page loads itself again, with its marks, filter and page: it showed the new HTML with
  the old style sheet.
- **Log page** (`/log`): the latest 5,000 messages, new ones every two seconds, with a filter by text and level. They are
  kept in memory only, so the page begins with the start of namer.
- **Instance name:** with the environment variable `NAMER_INSTANCE_NAME` set (e.g. to the container name), it is
  shown at the right end of the navigation bar and in the page title, to tell several instances apart.
- **Stash** (`[stash]`): every finished movie is added to a Stash server and filled with title, studio, performers, tags
  and cover of the very scene namer assigned (by its ThePornDB id, by fingerprint only if there is none; phashes are not
  unique). Stash works its jobs off one by one, so namer notes the movies in `namer_stash.json` (`database_path`) and
  the watchdog follows them up; restarts and outages lose nothing. The path has to be the same for both, inside a library.
  `stash_dirs` limits it to some directories. A movie that another program renames, before or up to a
  day after it was added, is found again and scanned under its new name.

## Configuration

- `retry_time` also accepts `disabled` and `weekly [DAY] HH:MM`; unknown syntax fails loudly at start.
- New keys, all with defaults, so existing configs keep working: `[namer]` `requests_per_10_seconds`,
  `requests_per_minute`, `rate_limit_file`, `preferred_studios`; `[watchdog]` `watch_poll_seconds`, `review_stills`; `[stash]` `stash_enabled`, `stash_url`,
  `stash_api_key`, `stash_tpdb_endpoint`, `stash_dirs`.
- Environment variable `NAMER_INSTANCE_NAME` (optional): name shown in the web UI.

## Build / CI

- Images go to `ghcr.io/ferengi82/namer` (`docker_build.sh` with `IMAGE_REPO`/`PUSH_IMAGE`); the Dockerfile sets
  `CI=true` so pnpm installs without a TTY.
- The CI workflow can be started by hand; Codecov is skipped without a token.
- `sync-upstream.yml` pulls upstream automatically, but GitHub has switched its schedule off since 2026-07; upstream is
  merged by hand for now.
