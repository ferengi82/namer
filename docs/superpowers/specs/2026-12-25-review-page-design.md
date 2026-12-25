# Review page: assign failed movies by pictures

Date: 2026-12-25. Design approved in chat; this file is the written version.

## Purpose

Failed movies are assigned one at a time today: open the log or a search in a modal, compare text and a poster, press
Select. With thousands of failed movies per instance that is slow. The new page shows stills of each movie next to the
scenes it may be, so that most can be assigned by looking, many at once.

Out of scope: one page for several instances, changes to the table at `/failed`, other automatic matching rules.

## Page

`/review`, a new item "Review" in the navigation, in English like the rest. Each instance has its own.

For each movie:

- Head: file name, directory, duration, size, a button that opens the existing video player.
- Stills, spread evenly over the runtime. A click enlarges one.
- The 6 best candidates from the log: picture, site, date, title, performers, difference in runtime, phash distance,
  link to ThePornDB. The first one has the badge "Suggestion"; nothing is selected in advance.
- "Show more" for the remaining candidates of the log.
- Search by name (prefilled with the file name) and by phash. Results replace the candidates of this movie; "Back to log"
  restores them.
- "None of these" and "Delete". The latter only if `allow_delete_files` is on.

Above the list: 10, 20 (default) or 50 movies per page, search in the file name, sorting by match (default, best first),
name or date, and the filter all / open / marked / none of these.

A movie without a readable log has no candidates; the search is there all the same.

### Order of candidates

1. Phash distance of at most 8, closest first.
2. Runtime within 2 seconds.
3. The existing `name_match`, highest first.

Candidates that are equal by one rule are ordered by the next. A scene that is listed twice is shown once. "Suggestion"
is only shown if rule 1 or 2 applies to the first candidate.

## Marks and submitting

A click on a candidate marks the movie, another click on the same one unmarks it. Marks are kept in the `localStorage`
of the browser, under a key with the path of the page, so instances on the same host with different ports or roots stay
apart. Each holds the file, its size and the choice. A mark whose file is gone, or has another size, is dropped when the
page loads.

"Submit" shows how many movies will be renamed and how many deleted, and asks once. "None of these" is never submitted,
it only serves the filter. Then the browser sends the marks one after the other to the existing `/api/v1/rename` and
`/api/v1/delete`. Renaming therefore takes the normal queue, with scene number in the name and handover to Stash.

- Answer `true`: the movie leaves the list and its mark is dropped.
- Answer `false` or an error: the movie stays, with its mark and a message.
- Lost connection: submitting stops, all marks not yet confirmed stay.

`true` means queued. If the renaming itself fails, the movie returns to the failed directory as it does today.

## Server

`namer/web/review.py`, new, separate from `actions.py`:

- `review_page(config, listing, page, per_page, sort, query, show, marks, fresh)`: the movies of one page and the total.
  Reads the full logs only for the movies of this page.
- `FailedList`: the result of `get_failed_files`, kept between pages since it takes 5 s for 6,000 movies. Read again when
  the page is opened, and in the background once it is a minute old. Files shown or marked are looked at each time.
- `candidates(log, duration)`: the ordered, distinct candidates. No access to files or network.

`namer/web/stills.py`, new:

- `Stills(config)` with `request(files)`, `get(file, number)` and `clean_up()`.
- `request` replaces the waiting movies with those of the page just opened, top to bottom. Two workers, one movie each;
  a movie already begun is finished.
- Each still comes from the existing `FFMpeg.extract_screenshot`, 640 pixels wide (they can be enlarged), saved as JPEG.
- Stored in `<database_path>/stills/`, in a directory named after a hash of relative path, size, modification time and `review_stills`. A
  changed movie or count thus gets new stills. Written to a temporary name first, then renamed.
- A still that cannot be read is marked as failed and not tried again until the program restarts.
- `clean_up` removes stills of movies no longer in the failed directory, at the start and once a day. It only touches
  directories with a name of its own pattern inside `stills/`. If the failed directory cannot be read or is empty, it
  removes nothing, since a missing mount looks the same.

Routes, next to the existing ones:

| Route | Purpose |
|---|---|
| `GET /review` | the page |
| `POST /api/v1/review` | movies and candidates of one page; also calls `Stills.request` |
| `POST /api/v1/review_search` | scenes for one movie, by name or phash |
| `POST /api/v1/stills` | which stills of the movies are there, one request for the whole page |
| `GET /api/v1/still?file=&number=` | 200 JPEG, 202 not ready yet, 404 not available |

The filter by marks is known to the browser only. It sends the marks (file, size, kind) with the request to `/api/v1/review`.

The browser asks for stills that are not ready again every 2 seconds, only for movies on the current page, and shows a
placeholder until then.

`file` is checked with the function that protects the video stream now (`_resolve_requested_file`), moved to a place both
can use. Search results and logs contain text of others: it is escaped in the templates and never inserted as HTML.

## Setting

`review_stills` in the section `[watchdog]`, default 8, 0 to 24. 0 turns stills off. A change applies after a restart;
stills are stored per count, so none are mixed.

## Tests

- Candidates: order, ties, duplicates, no duration, no log, suggestion or not.
- Page: paging, sorting, search, filter by files, movie gone meanwhile, damaged log.
- Stills: count, 0, cache, changed file, unreadable movie, precedence of a new page, clean-up with an empty or missing
  failed directory.
- Routes: traversal, absolute path, symlink out of the directory, 200/202/404.
- In Chrome against a throwaway instance with generated test movies: mark, reload, change page, submit, error, delete.
- The existing test suite, ruff, the webpack build and the Docker build with Python 3.14.

## Delivery

One feature on `main`, described in FORK.md. The containers are updated after CI; no config has to change, since the
default applies.
