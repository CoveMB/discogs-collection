# Discogs collection tools

This repo contains small Python CLIs for working with Discogs collection export
CSVs. The main workflow is:

1. Enrich a Discogs export with explicit `Style` and `Genre` metadata from the
   Discogs release API.
2. Map those Discogs terms to local playlist labels.
3. Export full TuneMyMusic-style playlist master CSVs into per-playlist folders.
4. Create split CSVs from each playlist master, defaulting to 500 rows per file.
5. Rebuild configured release playlists from ordered release IDs when defined.
6. Optionally publish Spotify playlists from those playlist CSVs, or run an
   explicit dry-run preview first.

You can also define durable release playlists as ordered Discogs `release_id`
values in `config/playlist-map.json`, or create an ad-hoc release playlist from
explicit IDs. Neither workflow adds those releases or playlist associations to
the collection master.

The durable file is the enriched master CSV. By default that file is:

```text
collection/enriched-collection.csv
```

The scripts are local-first. They read and write CSV, JSON cache, and plain text
report files on disk. The enrichment, playlist exporter, and release-ID
playlist scripts can call Discogs. The Spotify publisher can call Spotify to
plan playlist changes, and it creates or updates Spotify playlists unless you
pass `--publishing-dry-run`. The Spotify dedupe command can remove exact track
URI duplicates from repo-managed Spotify publisher playlists, but only when you
pass `--apply`.

## Get a Discogs collection export

Start with a Discogs collection export CSV, not a Marketplace inventory export.
In Discogs, open your Collection page from your dashboard or the profile menu.
Use the collection settings/options area to choose `Export My Collection`.
Discogs redirects you to the Export page. Select `Collection` from the dropdown,
choose `Request Data Export`, then download the CSV after Discogs says the file
is available.

Discogs documents this flow in its Collection feature help page:
<https://support.discogs.com/hc/en-us/articles/360007331534-How-Does-The-Collection-Feature-Work>

`scripts/discogs_style_enricher.py` reads the `release_id` in each row, looks up
the matching Discogs release, and writes the explicit Discogs styles and genres
into `Style` and `Genre` columns.

The tool is built for repeat use. Keep one enriched CSV as your master file,
then merge each new Discogs collection export into that master. Export rows with
new `release_id` values are appended. Export rows whose `release_id` already
exists in the master refresh that master row's export fields in place. Export
rows with missing `release_id` values are skipped and listed in the report.
Already-filled style or genre values are preserved by default, and only missing
metadata is looked up.

## What the enricher changes

The script adds these columns when they are missing:

- `Style`
- `Genre`
- `Style Notes`
- `Genre Notes`
- `Updated At`

The enrichment columns are kept together. If the CSV already has `Style`, the
enrichment block is placed at that position. Otherwise the columns are added
after `Released` when that column is present. The output keeps `release_id` as
the first column when that column exists.

`Style` contains a comma-separated list of styles, for example:

```text
Soul, Funk, Electro, Deep House
```

`Genre` contains a comma-separated list of Discogs genres, for example:

```text
Electronic, Hip Hop
```

The audit columns explain what happened:

- `Style Notes` records style-specific context, such as a master release ID,
  failed lookup source, missing `release_id`, or `no explicit styles found`.
- `Genre Notes` records the same kind of context for genre lookups, including
  `no explicit genres found`.
- `Updated At` is a UTC timestamp written when the script fills a style or
  genre, or when it marks a row as blank or errored.

Lookup source and status are not written as CSV columns. They are kept in the
local JSON cache for audit/debug use.

If an older CSV still has `Style Source`, `Style Status`, or `Style Updated At`,
the current output drops those legacy columns. When `Updated At` is blank and
`Style Updated At` exists, the script copies that legacy timestamp into
`Updated At`.

Rows with existing `Style` or `Genre` values are left alone unless you pass
`--refresh-existing`. Preservation is field-specific, so a row with an existing
`Style` and a missing `Genre` still gets a genre lookup.

## Quick start

From the repository root, put one Discogs collection export CSV in `export`.
Then run:

```bash
python3 scripts/discogs_style_enricher.py
```

The script reads the only CSV in `export`, validates that it has the expected
Discogs export columns, and writes the enriched master file to:

```text
collection/enriched-collection.csv
```

If the master file does not exist yet, the script creates it from the export.
After a run with no lookup errors, the processed export is moved to `processed`.
If lookup errors occur, the export stays in `export` so you can rerun it.

When run in an interactive terminal, the script shows row progress on `stderr`
with a same-line progress bar, row count, and percentage. The final run summary
still prints at the end. Progress output is suppressed when `stderr` is not a
terminal, and you can turn it off with `--no-progress`.

You can still pass explicit paths when you want to run against a specific file:

```bash
python3 scripts/discogs_style_enricher.py \
  --export /path/to/new-discogs-export.csv \
  --master /path/to/master-with-styles.csv
```

## Recommended workflow

1. Export your collection from Discogs as CSV.
2. Put that CSV in `export`. Leave exactly one CSV in that folder.
3. Run `python3 scripts/discogs_style_enricher.py`.
4. Open the generated report and check rows listed as blank, not sure, or error.
5. Review any new Discogs style or genre terms listed in the report.
6. Keep `collection/enriched-collection.csv` as your master for the next run.
7. When you want playlist labels, run `python3 scripts/discogs_playlist_mapper.py`
   against the enriched master.
8. When you want TuneMyMusic import files, run
   `python3 scripts/discogs_playlist_exporter.py` against that mapped master.
9. Run `python3 scripts/discogs_playlist_splitter.py` to create split CSVs from
   each playlist master.
10. Upload the split CSVs to TuneMyMusic when you want to create the actual
   streaming-service playlist, or run the Spotify publisher described
   below to preview direct Spotify publishing.

This workflow avoids redoing work. The enrichment script keeps a local JSON
cache beside the output CSV, so later runs can reuse earlier release lookups.

The `export` folder may contain non-CSV files, but it must contain exactly one
CSV. If it contains zero CSV files or more than one CSV file, the script stops
before doing any lookups.

## One-command playlist workflow

To run the complete collection and configured-release workflow in order, use:

```bash
python3 scripts/discogs_make_playlists.py
```

With no options, the command uses the same defaults as the individual scripts:

- enrich from `export` into `collection/enriched-collection.csv`
- map playlists in `collection/enriched-collection.csv`
- export playlist master CSVs into folders under `collection/playlists`
- write split CSVs under each playlist folder, using `config/workflow.json`
  when it exists and creating it with 500-row defaults when it does not
- rebuild, split, and safely clean up configured release playlists under
  `collection/playlists/release-playlists`
- publish the configured release playlists in exact-mirror replace mode when
  Spotify is selected
- run the normal mapped-playlist publisher last, creating a default publisher
  config that skips Spotify when `config/publisher.json` does not exist

The exact step order is enrichment, mapping, normal playlist export, normal
playlist splitting, configured release playlists, and the normal playlist
publisher. If `--playlist-output-dir` is set, configured output goes under
`<playlist-output-dir>/release-playlists`.

The command stops before the next step when a step exits with a nonzero status.
For example, if enrichment reports lookup errors, mapping and every later step
are skipped. If configured generation, splitting, cleanup, or Spotify publishing
fails, the final normal playlist publisher does not run. Check the relevant
report, then rerun after the issue is resolved.

The combined command uses `DISCOGS_TOKEN` from the process environment or `.env`
for live lookups. [Discogs authentication setup](#authentication-and-rate-limits)

Common path overrides are available when you want the same master file or config
used across the full workflow:

```bash
python3 scripts/discogs_make_playlists.py \
  --export export/latest-discogs-export.csv \
  --master collection/enriched-collection.csv \
  --config config/playlist-map.json \
  --workflow-config config/workflow.json \
  --publisher-config config/publisher.json \
  --playlist-output-dir collection/playlists \
  --split-report reports/playlist_splits.txt
```

The workflow script reads `default_publisher` from the publisher config when
you omit `--publisher`. The default config sets `default_publisher` to `none`,
so the final step prints a skip notice and does not call Spotify. To publish
from the combined workflow, pass `--publisher spotify` or set
`default_publisher` to `spotify`. Add `--publishing-dry-run` when you want the
resolved Spotify publisher to preview changes without creating or updating
playlists.

Pass `--skip-publish-playlist` to skip Spotify publishing for both configured
release playlists and normal mapped playlists for one run, even when the
publisher config defaults to Spotify. This is a convenience alias for
`--publisher none`.

When Spotify publishing is enabled, the combined workflow accepts
`--max-new-searches-per-run N` and passes it to the Spotify publisher. Use `0`
for an uncapped publisher run.

When `config/publisher.json` is created, its defaults are:

```json
{
  "default_publisher": "none",
  "playlist_prefix": "",
  "playlist_suffix": "",
  "release_playlists_prefix": "",
  "release_playlists_suffix": ""
}
```

`default_publisher` must be `spotify` or `none` and controls the combined
workflow when you omit `--publisher`. The Spotify publisher uses
`playlist_prefix` and `playlist_suffix` for normal mapped playlists, and
`release_playlists_prefix` and `release_playlists_suffix` for configured release
playlists. All four values must be strings and default to empty strings when
omitted. Existing explicit values remain unchanged.

The empty normal `playlist_prefix` fallback is an intentional compatibility
change from older versions, which used `"Discogs - "`. After upgrading, a
missing publisher config or an existing config that omits `playlist_prefix`
causes local `House` to target Spotify playlist `House` when Spotify publishing
is enabled; an existing `Discogs - House` playlist is not renamed or migrated.
To keep the earlier target names, set `"playlist_prefix": "Discogs - "`
explicitly. Configured release playlist affixes remain independent of this
normal-playlist setting.

## Spotify publisher

`scripts/publishers/spotify/publish_playlist.py` reads the per-playlist master
CSVs under `collection/playlists`, matches rows to Spotify tracks, fetches the
current Spotify playlist state, and writes a local publish report. When you run
this script directly, it creates or updates Spotify playlists by default. Pass
`--publishing-dry-run` to preview the same decisions without writing to Spotify.
There is no `--apply` flag for publishing; omitting `--publishing-dry-run` is
the mode that can write changes.

Spotify settings come from `.env` by default. Copy `.env.example` to `.env` or
create `.env` with:

```text
SPOTIFY_CLIENT_ID="your-client-id"
SPOTIFY_REDIRECT_URI="http://127.0.0.1:8765/callback"
```

To create the Spotify app and fill `.env`:

1. Open the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard).
2. Create an app. Spotify asks for an app name, description, and developer terms
   confirmation.
3. Open the new app settings and add the same redirect URI you will put in
   `.env`, for example `http://127.0.0.1:8765/callback`.
4. Save the app settings, then copy the app's Client ID into
   `SPOTIFY_CLIENT_ID` in `.env`.
5. Leave `SPOTIFY_REDIRECT_URI` set to the exact redirect URI saved in the
   Spotify app settings.

Use a numeric loopback IP in the redirect URI, such as `127.0.0.1`; Spotify's
[redirect URI rules](https://developer.spotify.com/documentation/web-api/concepts/redirect_uri)
do not allow `localhost`, and this local callback also rejects `localhost`,
`0.0.0.0`, and non-local hosts. The script uses a local PKCE flow, so it does
not read or need a Spotify client secret. Do not add a client secret to `.env`
for this script.

The script writes the token cache to:

```text
config/cache/spotify-token.cache.json
```

The track match cache is separate from the generated playlist CSVs:

```text
collection/cache/spotify-track-matches.cache.json
```

The cache is JSON, ignored by git, and keyed by release ID, track number, artist,
album, and track name. The publisher reads it before searching Spotify. It stores
`matched`, `ambiguous`, and `unmatched` decisions so later runs can avoid repeat
searches. Search errors are not cached.

Append publishing also keeps a small publish-state cache:

```text
collection/cache/spotify-publish-state.cache.json
```

This cache records tracks the publisher has seen in, or successfully added to, a
target Spotify playlist. It is separate from the match cache because dry runs and
failed searches can populate match data without proving that a track has ever
belonged in the Spotify playlist.

Preview the publisher without writing to Spotify:

```bash
python3 scripts/publishers/spotify/publish_playlist.py \
  --playlist-output-dir collection/playlists \
  --publishing-dry-run
```

To process only specific playlists, pass one or more explicit selectors:

```bash
python3 scripts/publishers/spotify/publish_playlist.py \
  --playlists "House" collection/playlists/Techno
```

Each selector can be a playlist display name, playlist folder name, playlist
folder path, or playlist master CSV path. Omit `--playlists` to process every
playlist. The value `all` is not accepted for `--playlists`; omitting the flag is
the all-playlists path.

At startup, the script reuses a valid cached token or refreshes an expired one.
If the cache is missing, invalid, cannot be refreshed, or lacks the required
Spotify scopes, it opens the Spotify login page and then continues the run. The
publisher requests playlist read/write access and `user-read-private`; it uses
the profile scope only to identify the current Spotify user before choosing a
playlist target. To force a fresh login, pass `--reauthorize`:

```bash
python3 scripts/publishers/spotify/publish_playlist.py --reauthorize
```

When run in an interactive terminal, the script shows a same-line progress bar
on `stderr`. `Reconciling Spotify playlists` means it is checking source rows
against saved matches and current playlist contents. The label changes to
`Updating Spotify playlists` while it writes changes, then returns to
reconciliation. The count and percentage always describe source rows checked
in the current pass, not tracks uploaded. Each pass starts at zero; append mode
skips tracks already present. Dry runs show `Planning Spotify playlists`. You
can turn the progress bar off with `--no-progress`.

Spotify target playlist names come from `config/publisher.json`. The publisher
uses `playlist_prefix` and `playlist_suffix` around each local playlist folder
name. With the default config, local `House` publishes to Spotify playlist
`Discogs - House`. Existing targets must be owned private playlists. The
publisher ignores followed playlists with the same name and creates an owned
private playlist instead. Public and collaborative playlists with the target
name are rejected before any track writes.

The sync mode defaults to append:

```bash
python3 scripts/publishers/spotify/publish_playlist.py \
  --publisher-sync-mode append
```

In append mode, the publisher fetches the existing Spotify playlist first. For
ordinary matches, it reports `already_present` when the same artists, album,
and track already exist in the target playlist, even with a different Spotify
URI. For a resolved edition tie, the existing URI must belong to the proven
group. The report names that existing URI, including when Spotify returns it
without track metadata. When the publisher finds no proven existing copy, a
complete identity match outside the group sends the row to review.
Conflicting complete playlist metadata for a proven URI also sends the row
to review.

The publisher skips and reports duplicate artist, album, and track matches
within the same source run.
When either match came from an edition tie, a duplicate also requires a
shared Spotify URI. An ordinary match contributes its selected URI and an
edition match contributes its proven group. A later conflicting row stays in
review, including when both matches share a URI and give different ISRCs.
The same artist and track can still be added when it appears on a different
album.

An edition match checks every URI in its proven group against recording
observations from earlier source rows. A conflict sends the later row to review
and excludes its cached match from album recovery. The row stays in review on
later runs, even when only that row is selected. An explicit match-cache
refresh or manual override can revisit it. Append still checks planned and
existing playlist items for conflicts. Replace stops before writing when a
source conflict sends a row to review.

Append mode is source-aware. If a track is missing from Spotify but the
publish-state cache shows that the publisher already knew that track for the
target playlist, the script inserts it before the next current source-order
anchor. Manual Spotify-only tracks keep their relative order. If the missing
track is new to the publisher, the script appends it to the end. A track deleted
before the publish-state cache ever observed it cannot be distinguished from a
newly seen track, so the first source-aware run may still append that track.

Append publishing is incremental. The publisher reads the playlist CSVs in
source order and checks the local Spotify match cache before searching Spotify.
For uncached rows, it makes up to 500 new Spotify searches per run by default.
Album searches and track searches count against that limit. Fetching the tracks
from an album does not count as a search. Cache hits do not count either. As
matched tracks are found, the publisher writes source-aware append batches of up
to 100 new URIs, saves the match cache and publish-state cache, and rewrites the
report. When the search budget is reached, the run exits successfully with a
partial run status. Album matches found by the last allowed search are saved
before it exits. Later runs start from the CSVs again, reuse cached matches,
fetch the current Spotify playlist contents, and skip tracks that are already
present.

To change the per-run search budget:

```bash
python3 scripts/publishers/spotify/publish_playlist.py \
  --max-new-searches-per-run 50
```

Use `--max-new-searches-per-run 0` for an uncapped pass. In bounded mode, if Spotify throttles
before the default 500 new searches, rerun the publisher after the cooldown and
use a lower value such as `50` or `25`.

The standalone publisher also accepts `--request-interval-seconds N` to space
Web API request starts. `N` must be finite and non-negative; the default is
`0` in bounded mode, which adds no pacing delay. For example, this preview spaces requests by
at least one second:

```bash
rtk proxy python3 scripts/publishers/spotify/publish_playlist.py \
  --publishing-dry-run --request-interval-seconds 1
```

Spacing applies to searches, pagination, playlist reads, writes and retries.
Playlist safety reads still run for cached decisions. Retry waits count toward
the spacing interval, so a long retry wait can satisfy it. The search budget
still applies with pacing, and Spotify may still throttle requests. Normal sessions
renew tokens after waiting, immediately before the next Web API attempt, using
the existing 60-second expiry leeway. Rotated tokens are saved atomically before
use. An explicit 401 triggers one forced refresh and one retry; a second 401,
403, lost scopes, missing/revoked refresh token or token-save failure stops the
run. OAuth failures do not enter the Web API rate-limit retry loop.

Authentication stops save completed matches and confirmed publish state on a
best-effort basis, with a `needs action` report. Pending writes are not flushed;
partial-write details are preserved. A checkpoint failure is reported without
hiding the authentication error. The publisher never opens a browser mid-run.
Restart with `--reauthorize` after resolving the problem. It does not replay
uncertain writes after timeouts or server errors. Raw access-token overrides
bypass renewal, and clients without a token provider keep their existing path.
Omit `--continuous` for ordinary bounded operation; omit the interval option too
to restore its default pacing. Collection,
release-playlist and dedupe commands retain their current defaults and flags.

The publisher saves completed matches after each album resolution,
every 25 completed row decisions, and at append checkpoints. This includes
negative decisions when few or no tracks match. A save failure stops further
publishing. Startup failures, later errors and Ctrl-C attempt to save each
available cache and a current report; a secondary save failure does not hide
the original stop. Ctrl-C returns exit code 130.

Stopping never sends pending writes. Reports retain confirmed additions and
identify a stopped create or append request whose remote outcome may be
uncertain. Resolve the cause before restarting, honor any reported cooldown,
and let the next run reread the actual playlist. These checkpoints use the
existing atomic cache writers, but do not make multiple files or Spotify
writes transactional. A killed process still needs a manual restart; arbitrary
crashes or concurrent remote edits have no exactly-once recovery guarantee.

Reports and the terminal summary show `Web API attempts` separately from
`Spotify searches`. Attempts include reads, writes, pages and retried or failed
transport calls in the current invocation; OAuth calls are excluded. Existing
checkpoints record the total reached when that report was written. A failure
before another report can be written leaves the last snapshot, not a guaranteed
final total. In-process callers without request instrumentation show
`unavailable` rather than zero. This changes no match, token or publish-state
cache format.

`Token refresh attempts` counts refresh requests during the publishing session.
Continuous runs also include startup refresh attempts; ordinary bounded runs
retain their session-only count. Reports snapshot this count, and the terminal
shows it on completion or an authentication stop. Raw-token and custom clients
without a renewable session show `unavailable`. OAuth attempts are separate
from `Web API attempts`.

For a large append run, `--continuous` advances through checkpointed search
passes and waits through resumable Spotify cooldowns:

```bash
rtk proxy python3 scripts/publishers/spotify/publish_playlist.py --continuous
```

This command writes to Spotify. Add `--publishing-dry-run` to preview: Spotify
reads and local cache/report writes still occur, but playlist creation and
updates do not. Continuous mode defaults to one second between Web API request
starts; an explicit interval must be finite and positive. Each 429 doubles that
interval up to `max(initial interval, 30)` seconds, without speeding up again
during the invocation. No interval guarantees freedom from throttling.

`--max-new-searches-per-run` becomes the budget for each pass, still defaulting
to 500. Use `0` to remove the cap. A fresh row that starts its track search can
finish its ladder and any eligible version-title review query after reaching the
cap. A cached miss needs remaining budget for its review query. Saved decisions,
completed album lookups, and completed review queries advance later passes.
The run returns success only after a full pass and reports
`processing complete; matches need review` if any rows need review.

A 429 checkpoints completed work before waiting. Any finite positive server
cooldown is honored in full, including hours; checkpoint time counts toward
that deadline. Ordinary 429s without a usable delay use 60, 120, 240, 480, then
900 seconds, resetting only after retained matching progress. An explicit
`QUOTA_EXCEEDED` response without a usable reset delay stops for user action;
the publisher does not guess a reset schedule. Cause, remaining duration and
available UTC resume time stay visible with `--no-progress`, at pause start and
at most once per minute. Ctrl-C during a wait returns 130 and retains the
available reason/deadline in the report. A persistence failure stops automatic
continuation.

Every resumed pass reloads the originally selected CSVs and current Spotify
playlist contents, checks the original account and playlist ownership/privacy,
and plans insertions again. New files discovered during the run are ignored;
a missing or invalid selected file or changed account stops the run. Confirmed
writes are retained and pending requests are never replayed as a saved queue.
API/transport errors and unreadable success responses stop for inspection;
a create or append result can be uncertain. Reauthorization is a separate
startup action, never an automatic browser prompt after a cooldown.

Reports separate `processing`, `waiting`, `complete`, `needs_action`,
`interrupted` and `failed` run states from the pass's `complete` or
`search_budget` stop reason. Invocation totals cover actual Web API attempts,
429s, explicit quota responses, token refresh attempts, completed passes and
cooldown wait seconds. Track/search/cache figures describe the current pass;
final source coverage comes from the final full pass, without adding repeated
rows into an inflated total.

Continuous mode supports standalone append and its dry-run equivalent. It
rejects replace mode, `--refresh-match-cache` and raw `--access-token` overrides
before authentication. Do a bounded cache refresh separately when needed.
Configured release publishing, wrappers and dedupe remain bounded. Keep one
publisher process per account/cache context. This is a foreground process,
without cross-process coordination or automatic restart after terminal closure,
reboot or process kill. Restart manually, honor any reported cooldown, and
preserve the match cache. A fixed-delay shell loop is not the supported
scheduler. Omitting `--continuous` does not undo Spotify writes already made.

Replace mode plans the final playlist from the matched local CSV rows in source
order:

```bash
python3 scripts/publishers/spotify/publish_playlist.py \
  --publisher-sync-mode replace
```

In dry-run replace mode, the report shows the playlist that would be written
without modifying Spotify. In the default publishing mode, replace mode stops
before writing if any row is ambiguous, unmatched, or errored. Spotify accepts up
to 100 URIs in one replace request, so the publisher replaces the first batch
and appends the remaining batches. If a later batch fails after the first
replace request succeeds, the report marks that playlist as partially replaced
so you know the remote playlist may need manual repair.

When checking Spotify, the terminal prints one line per target playlist:

```text
Playlist Discogs - House does not exist, creating
Playlist Discogs - House already exists with 42 songs, updating
```

In dry runs, the missing-playlist message says `would create` instead of
`creating`. The same messages appear in the report.

To write changes to Spotify, omit `--publishing-dry-run`:

```bash
python3 scripts/publishers/spotify/publish_playlist.py \
  --publisher-sync-mode append
```

The default matcher starts at the release level. It groups uncached rows by
`Release Id` across the selected playlists and reuses one album lookup wherever
that release appears. Releases with at least three tracks and one consistent,
nonempty album name are eligible. Single tracks, two-track releases, missing
release IDs, and inconsistent album names go straight to the track search
ladder.

An eligible release starts with an exact-name album search. The publisher ignores
results whose normalized album name differs from the source. Spaces between a
letter and a number do not affect this comparison, so `Chroma000` and
`CHROMA 000` share an album key. The same narrow spacing rule applies to title
anchors inside a validated album. Other word differences still fail. The
publisher fetches at most five distinct album tracklists. When namesakes crowd
the results, the publisher can also search by album and credited artist. A
complete Discogs pressing and complete Spotify results let it check plausible
editions within the same five-tracklist limit.

For a credit such as `North & Vale`, Spotify may list North and Vale as two
artists. The publisher accepts the separate credits when one edition has both
artists in order on the album and every track, with the same titles in the same
positions as the full pressing. Each selected track must also be playable.
Conflicting editions stay in review.

The publisher validates each fetched album as a sequence before using its
positions. It requires at least two exact title and full artist-set matches in
the same order. These matches are sequence anchors. A gap can align by position
only when both sides contain the same number of tracks, the gap has at most
three tracks, every paired row has the same nonempty full artist set, and the
Spotify track is available. This covers releases where Discogs uses titles such
as `1`, `2`, and `3` while Spotify uses names for the same first three tracks.
It also covers a misspelling inside a gap when the surrounding anchors and
artists agree. Conflicting anchor order, an added or missing track, an artist
mismatch, or a larger gap leaves those rows unresolved. If more than one Spotify
edition passes validation, the publisher does not choose between them.

Safely resolved album rows are cached immediately. Existing matched and manual
cache entries remain authoritative. For a partially cached release, a validated
album may replace an earlier ambiguous or unmatched decision while it resolves
the uncached rows. Any remaining rows use the existing track search ladder, so
an album mismatch does not block the release. An album API failure stops the run
instead of starting many fallback searches. Rate-limit stops use the same
saved-cache and partial-report behavior described below.

If an ordinary track search cached a Spotify album ID with the same normalized
album name, the publisher can validate that album when album search returns no
matching title. If every fetched matching-title album fails sequence validation,
the publisher considers eligible cached IDs it has yet to fetch. It fetches at
most five distinct tracklists across the search results and cached IDs. If the
cached group would exceed that limit, it skips the entire group.

After direct results fail validation, exactly one cached edition must pass
sequence validation. The returned tracklist must match the source in count and
order. The cached album title, track titles, and full artist credits must agree
with the source after normalizing case and whitespace. The comparison preserves
Unicode, punctuation, and edition text. Conflicting album titles for the same
Spotify ID block recovery. Recovered matches apply only to the exact source
identity they proved, including when the cache is reused. Older versions skip
these saved matches. The publisher records completed cached assessments that
leave rows unresolved so it can skip repeat attempts with the same hints.
`--refresh-match-cache` requests fresh Spotify search results.

The track search ladder starts with a structured Spotify query using `Track
Name`, `Artist Name`, and `Album Name`. If that does not find a match, it tries
the same structured query without the album, individual artist names from safe
comma-separated artist lists, plain `artist title` text, and the existing
`Spotify Search Query` value. The matcher treats Unicode punctuation and symbols
as token separators before comparing track, artist, and album text, so curly
apostrophes and long dashes behave like their ASCII forms. It preserves letters
and marks across writing systems and recognizes equivalent Unicode encodings.

When track search ties at the track, artist, and album tier, the publisher
checks every observation of the tied URIs. Each must match the full Discogs
title, artist credits, and album name, preserving punctuation and version text.
The copies must have distinct Spotify album IDs, the same valid ISRC, and the
same playlist identity. The publisher excludes unavailable copies, prefers
ones Spotify marks playable, and breaks any remaining tie by URI. Missing
playability leaves market availability unknown. Incomplete or conflicting
recording evidence leaves the tie in review. Before applying a newly resolved
edition tie, independently verify that the Spotify recording matches the track
on the Discogs release. When strict title and full artist credits tie across
different albums, the publisher checks all observed competitors before
choosing a playable copy with a shared ISRC. It prefers the source album
when available and uses the Spotify URI to break a remaining tie.

A separate letter-number spacing rule can match titles such
as `Chroma001 Helium` and `CHROMA 001 HELIUM`. The albums must also match under
that rule, and every Discogs artist must appear in Spotify's artist list. One
qualifying candidate is matched; multiple candidates remain ambiguous. When a
source title ends in `(Original Mix)`, the ladder also tries the structured and
plain-text queries with that suffix removed. Discogs
and Spotify may put a feature credit in different places. The matcher can handle
a supported feature marker that appears in the Discogs title but not the Spotify
title, or in the Spotify title but not the Discogs title. When the marker is in
the Discogs title, the ladder also searches for the base title. It recognizes
trailing `feat.` or `ft.` credits, standalone parenthesized or bracketed `feat.`
credits, and a `feat.` credit at the end of a parenthesized mix name. It leaves
`featuring` and malformed forms unchanged. This one-sided title fallback
requires the same base title, at least one non-feature Discogs artist in
Spotify's artist list, and every artist named by the feature credit in that
list. It does not infer a missing feature name. The matcher prefers a matching
album but can accept one unique source-and-featured-artist match when Spotify
uses a different album name. The matcher also handles cases where Spotify adds
a leading `In` to a title that Discogs stores without it. It accepts that
difference only when the Discogs title has at least two words, the remaining
normalized title is identical, and both the artist and album match. It completes
the search ladder before accepting this title variant, so an exact title can
still win and multiple qualifying variants remain ambiguous. Exact titles stay
ahead of these fallbacks. The Original Mix fallback requires a matching artist
and prefers a matching album, but it can accept one unique track-and-artist
result when Spotify uses a different album name.

Spotify sometimes adds `Original` or `Original Mix` to a title that Discogs
stores without an annotation. The matcher removes a trailing dashed,
parenthesized, or bracketed Spotify annotation for comparison. It also accepts
the observed `Orginal Mix` spelling. This rule requires an exact base title,
the same complete artist set, the same nonempty album name, and one unique
candidate. Other version labels are not removed by this rule.

Spotify can repeat a performer's name in a title. For example, if Discogs
credits North and Sol on `Night Ferry`, Spotify's `Night Ferry (with Sol)`
or `Night Ferry featuring Sol` can match when Spotify lists both artists
separately. The publisher compares
the full title and exported credits, preserving accents, punctuation and
version labels. `Night Ferry (Live) (with Sol)` therefore requires
`Night Ferry (Live)` on Discogs. The Discogs export flattens credits into
one field, so a comma inside a band name can look like an artist separator.

After the ordinary searches complete, one playable copy with complete
metadata can match on any album. With multiple copies, Spotify must mark
each one playable, supply the same recording code (ISRC) on distinct albums,
and identify exactly one copy on the source album. That album can also end
in the same repeated credit. Otherwise the competing copies stay in review.
The report shows the selected Spotify title. Append uses its usual duplicate
checks with the selected URI.

The publisher can recognize a composer prefix such as `A. Reed: ` on the
source album when the remaining title, the composer label and the source
performers agree. If a broad search is truncated, a complete title-and-artist
search and matching Discogs and Spotify release credits and track order can
still confirm the candidate. The tracklist must corroborate a shared artist
credit beyond the composer. Conflicting results keep the track in review.
For a title with `and` or `&`, the publisher checks the surrounding text and
full credits. A short spelling difference in an artist or title, such as
an omitted accent, needs stronger evidence. The publisher checks the track's
position on a complete release, using two other matching titles and
corresponding credits. When broad text searches return more hits than Spotify
shows on the first page, both the track/artist/album and track/artist searches
must independently identify the same recording at that position. Append reports
that URI as already present if the playlist contains it and its known metadata
agrees. If it is absent, the preview lists it under tracks to add.
The recording review command can verify spelling
differences when a complete release is unavailable.

After ordinary searches miss, the publisher can check up to three pages of a
plain song-title search. It can choose a playable copy with the exact title and
all exported artist credits, including a copy on another album. Search totals
can change between pages. The publisher checks each page's offset and requires
the last page to have no next link before accepting the result. Incomplete
coverage and competing recordings keep a candidate in review.

Rows that still have no match after the search ladder get one tightly
constrained typo check. The source and Spotify album must match, and their
album names must be nonempty. Their normalized artist sets must also be nonempty
and contain the same names. The titles must have the same number of words with
exactly one differing ASCII word of at least five characters. A one-edit spelling difference is
allowed. Titles of at least 20 characters may differ by up to three edits when
those edits affect no more than 10 percent of the normalized title. Version
words such as `mix`, `remix`, `edit`, `live`, and `dub` cannot be the differing
word. One qualifying candidate is matched; multiple candidates are reported as
ambiguous. Numeric titles and broader title changes remain unmatched.

If no ordinary title match is found after the full search ladder, the matcher
can use one version substitute. It recognizes trailing `Remastered`, `Remaster`,
`Live`, `Edit`, and `Radio Edit` labels when they are enclosed in parentheses or
brackets, or separated from the base title by a dash. Case and punctuation-only
differences, such as `(LIVE)` and `(Live)`, are ordinary matches and do not use
the substitute rule. A substitute requires the same normalized base title and
every Discogs artist in Spotify's artist list. Only one side may have the
version label, so a `Live` source is not replaced by a `Remastered` candidate.
The album may differ because Spotify may list the substitute on another release.
One candidate is accepted. Multiple candidates remain ambiguous. Source titles
with a recognized version label also get base-title search queries, but the
matcher finishes the ordinary search ladder before accepting a substitute. An
exact candidate returned by a later query therefore wins.

After album lookup and ordinary track matching, an eligible unmatched row can
run one additional query using its base title and full artist credit. The source
title must end in a recognized version label, such as `(2019 Remaster)`, and an
ordinary candidate must share the base title and full artist credits. This also
applies to cached misses. The report lists compatible new candidates for manual
review, and the row stays unmatched. Album lookup uses the ordinary candidates.

The cache records the extra query after a successful response, including an
empty result, or when Spotify rejects it for length. A pause or temporary search
error preserves the ordinary miss for a later retry. Once you verify a candidate
against the source recording, use the [manual Spotify match importer](#import-manual-spotify-matches).

The Spotify match cache stores `matched`, `ambiguous`, and `unmatched` decisions.
Later runs reuse those decisions and completed review queries. Searches that
fail temporarily can be retried. Typo-derived matches, position-derived album
matches, letter-number spacing matches, Spotify Original annotation matches, albums
recovered from cached track candidates, version substitutes, and resolved
edition ties, spelling recovery and credit rules are version-sensitive. The first
run after this update can spend its search budget rechecking older misses,
ambiguities and matches that depended on older text comparison. Valid cached
matches remain reusable, and colliding source rows can retain separate decisions.
Album cache records keep the Spotify album ID and the match strategy for audit.
Each new invocation rechecks the release evidence for a joined credit or a
spelling resolved through those two targeted searches. Continuous append can
reuse verified evidence between passes while rereading the target playlist.
If a small per-run limit is spent rechecking the same early releases on each
restart, use `--continuous` or increase `--max-new-searches-per-run`.
For a resolved edition tie, the cache keeps the chosen URI and every proven
copy. The publisher checks the current matcher version and the source title,
artist credits, and album name before reusing that evidence for matching,
append, or album lookup. Older ambiguous records can lack the ISRCs needed to
resolve an edition tie.
To recheck every row and replace cached decisions with fresh Spotify results
without writing playlist changes to Spotify, run:

```bash
python3 scripts/publishers/spotify/publish_playlist.py \
  --publishing-dry-run \
  --refresh-match-cache
```

If you omit `--publishing-dry-run`, the publisher also creates or updates
Spotify playlists according to the selected sync mode.

The report includes run status, summary counts, playlist checks, per-row publish
decisions, review sections, and the final planned playlist state. The summary
separates album matches from cache hits and track-search matches. The final-state
section lists position, status, artist, track, album, and Spotify URI for each
playlist. In append mode it starts with the current Spotify playlist order and
then adds the planned new tracks. In replace mode it shows the replacement
playlist. Ambiguous, unmatched, and error rows are not added to the final planned
state.

For an unmatched row, the report ranks the ordinary Spotify candidates for
diagnostic review instead of displaying the first search result. It prefers the
candidate with the strongest exact title, artist-set, and album evidence, then
uses title edit distance and stable text fields to break ties. The report labels
this the best diagnostic candidate and lists the title edit distance, exact or
partial artist evidence, and album evidence. It also shows the next two ranked
candidates when they exist. This ranking only changes the report. It does not
turn a candidate into a match. If an eligible release used album lookup before
an unmatched track search, the row's reason says whether no matching album title
was returned, too many editions were returned, sequence validation failed, or a
validated album resolved only part of the release. Failed sequence validation
also records the source and Spotify track counts, title and artist anchor counts,
anchor order, unequal or oversized gaps, positional artist mismatches, and
unusable Spotify tracks. If every query returns no candidates, the report says
so directly.

## Review Spotify candidates under Discogs artist name variations

Use this command after a publisher preview leaves tracks on one Discogs pressing
ambiguous or unmatched. Pass the pressing's release ID and the generated playlist
root. The command reads the master CSV in each immediate playlist folder.

```sh
python3 scripts/publishers/spotify/review_track_matches.py \
  --release-id 123456789 \
  --playlist-output-directory collection/playlists/release-playlists
```

The reviewer uses the publisher's match cache. Pass `--match-cache` if the
preview used a different file. It skips current matches, manual bindings and
recording-conflict holds. For a missing or stale assessment, run the ordinary
publisher preview on the same masters and cache first.

The command uses `DISCOGS_TOKEN` to read the selected pressing from Discogs.
It verifies each eligible track against the master CSV's exported track
number and reports the printed Discogs position separately. When the Discogs
credit documents a variation, it searches Spotify using the full title and
the credited and canonical names of the first contributor with a variation.
It checks every artist credit on returned tracks. A separately listed
featuring credit that may apply to the track keeps the row in review.
Each spelling search reads the first page of up to 10 hits. The normal Spotify OAuth session may
prompt for authorization or refresh and update the token cache. Use
`--env-file` or `--token-cache` to select the same settings as your publisher
preview.

The JSON report on stdout lists each Spotify URI and album, the spellings
that fit the track's credits, and each search or cached suggestion that
supplied the observation. It retains conflicting observations and identifies
skipped rows and incomplete queries. An incomplete request returns exit status
`1` with the available report. A title and credit can lead to multiple
recordings. Verify the performance before using a URI in a manual override.
The command leaves the generated masters, track caches, publisher state,
and Spotify playlists untouched.

## Propose a manual Spotify match by recording code

Add `--proposals` to verify eligible candidates using the source recording's
ISRC and save verified matches for manual review. Use a new JSON filename in an
existing directory.

```sh
python3 scripts/publishers/spotify/review_track_matches.py \
  --release-id 123456789 \
  --playlist-output-directory collection/playlists/release-playlists \
  --proposals ./spotify-recording-proposals.json
```

A saved ambiguous row can qualify from a current cached candidate, including
one with a supported spelling variation or unchanged artist credit. A previously
unmatched row needs a documented artist alias and an eligible cached or search
result. One eligible Spotify URI is enough to trigger the recording lookup.
If MusicBrainz has no link to the pressing, the review can report missing
Spotify metadata from up to ten known competitors on different albums.

The command looks up the exact Discogs pressing in MusicBrainz. It checks the
links in both directions, the barcode and label/catalogue pair, and the ordered
CD tracks or vinyl sides. The recording must have a single ISRC that MusicBrainz
links back to that recording alone. Spotify must return a complete first page
for that code and confirm that the recording is playable. The title, artist
credits, and durations must agree. A verified recording can come from another
album. When multiple editions qualify, the report explains the choice and shows
the other verified editions. The file keeps one override per printed track
position when the same recording appears more than once.

Before writing proposals, the command rereads the generated masters and match
cache. Source changes, new cache holds, and contradictory evidence can withhold
a proposal.

The JSON file contains only the overrides for the importer. It can be empty if
no track qualifies. Read the stdout report for tracks held for review or
incomplete catalog requests. Preview the file with the same playlist root and
match cache you used for the review. Review and approve each override before
applying it.

```sh
python3 scripts/publishers/spotify/manual_matches.py \
  --overrides ./spotify-recording-proposals.json \
  --playlist-output-directory collection/playlists/release-playlists
```

## Import manual Spotify matches

Use a manual override when you know which Spotify track to select. The importer
checks the release ID, track number, title, artist, and album against the
generated playlist masters. The text comparison keeps accents and non-Latin
characters. Preparation, preview, and apply all run offline.

Preparation and preview can run while a publisher is active. Before using
`--apply`, finish or stop all processes that write to the same match cache,
including any continuous publisher. Apply reads and replaces the entire cache.
Restart those processes after the import so an older in-memory snapshot cannot
overwrite the new matches.

### Prepare a hand-written map

Save your choices in a separate `choices.json` file. This example uses synthetic
release and track identifiers.

```json
{
  "publishers": {
    "spotify": {
      "321": {
        "1": "spotify:track:studio",
        "10": "spotify:track:handpicked"
      }
    }
  }
}
```

Put Spotify choices under the `spotify` key. The importer reports any other
publisher sections it skips. Use the one-based `Track Number` exported for the
release. A vinyl position such as `B1` identifies a different field.

Prepare a new review file outside the generated playlist folders, then check
the displayed Discogs source and Spotify target. You can choose an uncached
track URI. Its Spotify labels are shown as unknown, and append checks for the
exact URI even if those labels become available later.

```sh
python3 scripts/publishers/spotify/manual_matches.py \
  --prepare-map choices.json --output review.json \
  --playlist-output-directory collection/playlists/release-playlists
python3 scripts/publishers/spotify/manual_matches.py \
  --overrides review.json \
  --playlist-output-directory collection/playlists/release-playlists
python3 scripts/publishers/spotify/manual_matches.py \
  --overrides review.json --apply \
  --playlist-output-directory collection/playlists/release-playlists
```

The version 2 review file records all five source fields. If the song moves or
its identity at that position changes in a selected master, prepare a new
review. Conflicting Spotify labels for the same source and URI also stop the
import. For an intentional replacement, use `--replace-existing` when
preparing, previewing, and applying while the old cache match remains.

Keep publisher settings in `config/publisher.json`.

### Import a detailed override file

Use the same preview and apply commands with a version 1 file, such as a
recording proposal from the review command. The default playlist root is
`collection/playlists`.

```bash
python3 scripts/publishers/spotify/manual_matches.py \
  --overrides /path/to/manual-matches.json
```

The override file uses this format:

```json
{
  "schema_version": 1,
  "record_type": "spotify_manual_match_overrides",
  "matches": [
    {
      "release_id": "123456",
      "track_number": "1",
      "artist_name": "Source Artist",
      "album_name": "Source Album",
      "track_name": "Source Track",
      "spotify_uri": "spotify:track:example",
      "spotify_track_name": "Spotify Track",
      "spotify_artist_names": ["Spotify Artist"],
      "spotify_album_name": "Spotify Album",
      "spotify_album_id": "optional-album-id"
    }
  ]
}
```

After reviewing the preview, write the manual matches to the local cache:

```bash
python3 scripts/publishers/spotify/manual_matches.py \
  --overrides /path/to/manual-matches.json \
  --apply
```

The same source track can appear in several playlist masters. If distinct source
rows share the cache key for an override, the entire import fails before any
cache write.

An applied manual match remains authoritative across matcher updates for the
verified source. If another row shares the cache key, the publisher keeps that
row's automatic decision separately by source identity. Later passes and restarts
can reuse that decision. Use `--replace-existing` to replace a different matched
or manual Spotify URI or to bind a manual match to a different source that
shares the same cache key.

Normal publishing holds manual matches with incomplete source fields or an
invalid Spotify track URI for review. To restore the match, supply the five
verified source fields and the correct track URI, preview the import, then run
it again with `--apply`.

For a bounded Spotify track search, the client waits one second after HTTP
`502` and retries the same query once. The retry counts as an extra Web API
attempt within that search. A second `502` ends the search with an error.

In bounded mode, if Spotify rate-limits a request, the client waits and retries. It honors
finite positive `Retry-After` seconds, and uses a 60-second wait when the
header is missing or unusable, including zero, negative or non-finite values.
The default maximum accepted retry wait is 480 seconds. If Spotify keeps
returning `429` after three retries, or sends a `Retry-After` longer than the
allowed wait, the publisher
treats that as a rate-limit stop instead of a row-level search error. It saves
the match cache, writes an aborted partial report for rows already planned,
prints that report path, and exits with a nonzero status. In append mode,
completed append checkpoints stay written; uncheckpointed pending rows are not
written after the rate-limit stop. After the cooldown, run the publisher again
without `--refresh-match-cache` so it can reuse the saved decisions. The
completed report is rebuilt from the playlist CSVs and the match cache, so it
includes cached decisions from earlier attempts and new results from the final
run.

## Dedupe Spotify publisher playlists

`scripts/dedupe_playlists.py` checks provider playlists for duplicate tracks and
plans removals. The first supported provider is Spotify.

The script only considers Spotify playlists that are owned by the current user,
private, non-collaborative, and named with the publisher prefix or suffix from
`config/publisher.json`. With the default config, that means playlists named
like `Discogs - House`. Followed playlists, public playlists, collaborative
playlists, playlists with unknown privacy status, and playlists that do not
match the configured publisher naming are skipped. If both `playlist_prefix` and
`playlist_suffix` are empty, the script stops before calling Spotify because it
cannot identify repo-managed playlists safely.

Preview duplicate removals:

```bash
python3 scripts/dedupe_playlists.py --provider spotify
```

Preview duplicate removals for selected playlists:

```bash
python3 scripts/dedupe_playlists.py --provider spotify --playlists House Techno
```

Apply duplicate removals:

```bash
python3 scripts/dedupe_playlists.py --provider spotify --apply
```

Apply duplicate removals for selected playlists:

```bash
python3 scripts/dedupe_playlists.py --provider spotify --playlists House Techno --apply
```

`--playlists` accepts one or more selectors. Each selector can be the local
playlist label, such as `House`, the Spotify target name, such as
`Discogs - House`, or the Spotify playlist ID. Each selected playlist must still
pass the owned, private, non-collaborative, publisher-managed checks. If any
selector is blank, `all`, ambiguous, missing, or matches only skipped playlists,
the script stops before fetching playlist tracks.

The singular `--playlist` selector is not supported. Use `--playlists` even when
you want to process one playlist.

Duplicates are exact Spotify track URI matches inside the same playlist. The
same track URI in two different playlists is not a duplicate. For each duplicate
URI, the script keeps the item with the earliest Spotify `added_at` timestamp.
If timestamps are missing, invalid, or tied, it keeps the earlier playlist
position.

The report defaults to:

```text
reports/YYYY-MM-DD_HH-MM-SS_dedupe.txt
```

The report lists fetched playlists, eligible playlists, skipped playlists,
planned duplicate removals, and applied removals. It does not update collection
CSVs, playlist master CSVs, split CSVs, or Spotify match caches.

## Configured release playlists

Use configured release playlists for durable, ordered release selections that
remain independent of style and genre mapping. Define every playlist in the
optional `release_playlists` object in `config/playlist-map.json`, then rebuild
the complete configured set directly:

```bash
python3 scripts/discogs_release_playlist.py --from-config
```

Configured mode defaults to:

```text
--config config/playlist-map.json
--workflow-config config/workflow.json
--output-dir collection/playlists/release-playlists
```

It does not require a collection export or
`collection/enriched-collection.csv`. Release IDs may be absent from the
collection, and configured definitions never change enriched rows, their order,
or the `Playlists` column. The mapper continues to use only the existing
`playlists` term mappings.

Configured mode always rebuilds every definition; it has no per-playlist
selector. `--from-config` cannot be combined with `--name`, positional release
IDs, or `--release-ids-file`. An explicit configured `--output-dir` cannot equal
or sit inside `collection/playlists/on-the-fly`.

Each configured playlist has an isolated folder:

```text
collection/playlists/release-playlists/<configured-name>/<configured-name>.csv
collection/playlists/release-playlists/<configured-name>/.release-playlist.json
collection/playlists/release-playlists/<configured-name>/splits/*.csv
```

Folder and file names use the existing safe-name cleanup, while Spotify uses the
configured display name plus `release_playlists_prefix` and
`release_playlists_suffix`. Configured Spotify targets are checked against one
another and against normal mapped-playlist targets before Spotify is called.

For non-empty definitions, every release must return at least one usable
explicit Discogs track. A missing or unusable tracklist, lookup error, fallback
row, invalid definition, unsafe path, or split failure stops preparation. The
complete batch is prepared in staging first, so a preparation failure leaves
previously generated configured masters and splits unchanged, deletes no owned
folder, and makes no Spotify call. Successfully fetched records may remain in
the shared tracklist cache because that cache stores lookups only. A later
filesystem failure while committing staged files can still leave part of the
local batch updated; the failure report lists completed and failed paths.

Configured splits use the same `config/workflow.json` settings as normal
playlists: `max_rows_per_split`, `keep_release_tracks_together`, and
`create_new_split_files_for_new_releases`. `--max-rows` overrides the configured
row limit for one run. Existing stable-split behavior and warnings still apply.
An empty definition writes a header-only master and removes its generated split
CSVs.

The `.release-playlist.json` file identifies a folder as generated and owned by
configured mode. Removing a definition from the config deletes its local folder
only when the metadata has the supported schema and configured record type, its
playlist name matches the folder, and the folder contains only the known master,
metadata, and direct `splits/*.csv` content. Unknown folders without valid
configured metadata are not cleanup candidates: an inactive folder without
metadata is ignored, while an active path without metadata or any invalid
metadata fails preflight. Unexpected content in a folder scheduled for cleanup
blocks the command, preserves the folder, and prevents publishing.
Non-conflicting extra files in an active metadata-owned folder are preserved.

Removing a definition never selects, changes, clears, or deletes its Spotify
playlist.

When Spotify is selected, configured playlists always publish in `replace`
mode. By default, every source row must resolve before the publisher can make
any Spotify changes. The replacement follows the generated master's track order
and removes existing tracks absent from the replacement.

For a one-time partial publish, pass `--allow-partial` to the configured release
playlist command. After evaluating every source row, the publisher replaces each
eligible Spotify playlist with its matched tracks in source order and reports
the unmatched and ambiguous rows. Conflicting recording evidence can also hold
a previously matched row for review. Each local master still contains every
source row. A non-empty definition with zero matches is skipped. Search errors,
authentication failures, and reaching the search limit before all rows are
evaluated block all replacement writes.

Preview the counts and any existing Spotify tracks that would be removed before
applying a partial replacement.

```bash
python3 scripts/discogs_release_playlist.py --from-config --publisher spotify --allow-partial --publishing-dry-run
```

An empty release-ID array is authoritative. It writes a header-only local
master, creates no split CSV, and clears an existing Spotify playlist when
publishing succeeds. It does not create a missing Spotify playlist just to keep
it empty.

`--publishing-dry-run` previews external Spotify changes only. Local masters,
metadata, splits, and safe cleanup still follow the config. Spotify writes are
not transactional across playlists: a failure after writing starts may leave
earlier playlists updated and later playlists unchanged. A playlist with more
than 100 tracks can also be partially replaced if its first replacement batch
succeeds and a later append fails. The publisher report records these partial
states; there is no remote rollback.

## On-the-fly release playlists

Use `scripts/discogs_release_playlist.py` when you already have Discogs
`release_id` values and want a playlist without importing those releases into
the collection master. The script fetches Discogs tracklists and writes a
TuneMyMusic-style playlist master. It does not read or write
`collection/enriched-collection.csv`, does not run style or genre mapping, and
does not run the playlist splitter.

Preview a Spotify playlist from release IDs:

```bash
python3 scripts/discogs_release_playlist.py \
  --name "Friday Picks" \
  --publisher spotify \
  --publishing-dry-run \
  123456 789012
```

The script writes a TuneMyMusic-style master CSV under the on-the-fly playlist
folder:

```text
collection/playlists/on-the-fly/Friday Picks/Friday Picks.csv
```

Reusing the same playlist name rewrites that on-the-fly master CSV. Duplicate
release IDs are deduped in first-seen order and listed in the release playlist
report. You can pass release IDs as arguments, with `--release-ids-file`, or
with both. Files may use whitespace or commas between IDs.

If the playlist name contains characters that are unsafe in file names, the
folder and CSV file names are sanitized. The publisher name is still the exact
`--name` value. For example, `--name "Friday/Picks"` writes
`collection/playlists/on-the-fly/Friday_Picks/Friday_Picks.csv`, while Spotify
uses `Friday/Picks` as the target playlist name.

Names that would resolve outside the on-the-fly output folder are rejected. If
two different names sanitize to the same folder, the script stops instead of
overwriting the earlier playlist master. Reusing the same exact name still
updates that playlist's master CSV. The playlist folder stores a small
`.release-playlist.json` file to track the exact name.

The default publisher still comes from `config/publisher.json`, and `--publisher`
overrides it. If the resolved publisher is `none`, the script only writes the
CSV and report. If the resolved publisher is `spotify`, it publishes the
generated master CSV by exact path. On-the-fly release playlists do not use
`playlist_prefix` or `playlist_suffix`.

When this script publishes to Spotify, `--max-new-searches-per-run` uses the
same uncached search budget as the main Spotify publisher. The default is 500
uncached searches per run. Use `0` for an uncapped publisher run.

The release-ID workflow reuses the same local caches as the collection workflow:

```text
collection/cache/playlist-tracks.cache.json
collection/cache/spotify-track-matches.cache.json
```

These caches store lookup and match data only. The script does not use the
style and genre enrichment cache, and it does not store playlist labels or
collection row order. If a release from an on-the-fly playlist later appears in
a Discogs collection export, the main workflow adds it according to the export
and the existing master merge. The earlier on-the-fly lookup does not move it to
the front.

Normal runs of `scripts/discogs_make_playlists.py` use `collection/playlists`
and skip the nested on-the-fly playlist masters. If you want to publish or split
only those on-the-fly masters, point the command directly at
`collection/playlists/on-the-fly`.

You can also read release IDs from a file:

```bash
python3 scripts/discogs_release_playlist.py \
  --name "Friday Picks" \
  --release-ids-file release-ids.txt
```

This ad-hoc workflow is unchanged. It still uses
`collection/playlists/on-the-fly`, accepts and deduplicates direct release-ID
inputs, uses the exact `--name` as its Spotify target, does not create splits,
and defaults to `append` when Spotify publishing is selected.

## Playlist mapper

`scripts/discogs_playlist_mapper.py` is a separate local step. It reads an
enriched master CSV, reads a curated playlist map JSON, and adds or updates a
`Playlists` column. It does not call Spotify and it does not change raw
Discogs `Style` or `Genre` values.

Run it after enrichment:

```bash
python3 scripts/discogs_playlist_mapper.py
```

By default it uses:

```text
--input collection/enriched-collection.csv
--output collection/enriched-collection.csv
--config config/playlist-map.json
```

The mapper writes back to the input master by default. Pass `--output` when you
want to review the mapped CSV before replacing the master.

The mapper also writes a report by default:

```text
reports/YYYY-MM-DD_HH-MM-SS_discogs_playlist_mapper.txt
```

The report groups the run into summary, file path, and playlist association
sections. Each association shows the `release_id`, artist, title, and playlist
names written for that row. Rows with no mapped playlist are listed as `None`.
After a successful run, the mapper prints the same playlist association section
to the console after the output paths and row counts.

If the config file does not exist, the mapper creates an empty config with the
expected fields, prints what each field is for, and waits for you to press Enter
after filling it in. If stdin is not available, the mapper creates the config
and stops so you can fill it in before running again.

The mapper preserves existing rows, row order, and custom columns. It writes
`release_id` as the first column when that column exists. If the CSV already has
`Playlists`, that column is updated in place. Otherwise `Playlists` is inserted
after `Genre` when present, after `Style` when only `Style` is present, or at
the end as a fallback.

To inspect the playlist config without mapping any rows, run:

```bash
python3 scripts/discogs_playlist_config_printer.py
```

The printer uses `config/playlist-map.json` by default. If the file is missing,
it creates a blank config and prints it. It does not read or write the collection
CSV.

The config shape is:

```json
{
  "excluded_terms": ["Electronic", "Electro"],
  "playlists": {
    "Bossanova": ["Bossa Nova", "Bossanova"],
    "Breakbeat": ["Breakbeat", "Breaks"],
    "House": ["House", "Deep House", "Acid House"]
  },
  "release_playlists": {
    "Weekend Finds": ["123456", "789012"],
    "Clear This Playlist": []
  }
}
```

Local playlist names come directly from the canonical labels under `playlists`.
With the config above, `House` stays `House`. Publisher-specific prefixes and
suffixes belong in `config/publisher.json`. Do not put `playlist_prefix` in
`config/playlist-map.json`.

`excluded_terms` are cleanup rules for raw Discogs terms that should never create
playlist labels. They are exact term rules with case-insensitive matching.

`playlists` maps each canonical playlist label to the raw Discogs style or genre
aliases that should create that playlist. The canonical label casing is kept in
the output.

`release_playlists` is optional. If omitted, it behaves as an empty object, so
existing playlist-map files remain valid. Each key is a non-empty display name,
and each value is an ordered array of positive-integer strings. JSON numbers,
zero, negative or non-digit values, duplicate IDs within one playlist, and two
names that resolve to the same case-insensitive safe folder are rejected. Array
order controls release order, while Discogs track order controls track order
within each release. The same release ID may appear in different configured
playlists, and the ID does not need to exist in the enriched collection. An
empty array defines an authoritative empty playlist.

Mapping rules:

- `Style` and `Genre` are parsed as comma-separated term lists.
- Matching is case-insensitive and trims whitespace.
- `Style` is checked first.
- If `Style` creates one or more playlists, `Genre` is ignored for that row.
- If `Style` creates no playlist, `Genre` is used as the fallback.
- One row can receive multiple playlists.
- The same raw Discogs term can appear under multiple playlist labels; matching
  rows receive each label.
- Duplicate source terms do not duplicate playlist names.
- Playlist order follows the order of `playlists` in the config.
- Rows with no matching term get a blank `Playlists` value.

The mapper validates the complete config before writing output. It rejects
malformed JSON, unknown keys, missing or invalid `playlists`, invalid
`excluded_terms`, empty playlist labels, empty aliases, non-string aliases,
aliases that appear in both `excluded_terms` and `playlists`, and invalid
configured release definitions. It validates `release_playlists` but does not
use those definitions to populate the enriched master's `Playlists` column.

## TuneMyMusic playlist exporter

`scripts/discogs_playlist_exporter.py` reads a playlist-mapped enriched master
CSV and writes one TuneMyMusic-style master CSV per playlist. It does not call
Spotify, does not need Spotify credentials, and does not write to any external
service.

Run it after the playlist mapper:

```bash
python3 scripts/discogs_playlist_exporter.py
```

By default it uses:

```text
--input collection/enriched-collection.csv
--output-dir collection/playlists
--cache collection/cache/playlist-tracks.cache.json
```

Each playlist in the `Playlists` column gets its own folder and master CSV:

```text
collection/playlists/<playlist-name>/<playlist-name>.csv
collection/playlists/Techno/Techno.csv
```

Playlist folder and master file names come from the playlist labels. Characters
that are not safe in file names are replaced with `_`, repeated whitespace is
collapsed, an empty label becomes `playlist`, and case-insensitive folder name
collisions get a suffix such as ` (2)`.

The exporter writes a small TuneMyMusic import CSV:

```text
Release Id, Album Name, Track Number, Track Name, Artist Name,
Spotify Search Query
```

Despite the `Spotify Search Query` column name, the script only builds local
search text from artist, track, and album names. It does not call Spotify.
`Release Id` keeps each playlist row linked back to the enriched master CSV.

For each release row with a playlist, the exporter uses `release_id` to fetch the
Discogs release tracklist, caches the parsed tracklist, and writes one output row
per track. If a release belongs to more than one playlist, its tracks are written
to each matching playlist CSV. `Track Number` is the track order inside the
release export, starting at `1`. It is not the raw Discogs track position.

Discogs tracklists can contain headings, indexes, and nested `sub_tracks`. The
exporter flattens usable `sub_tracks`, skips non-track headings, and uses a
track-level artist when Discogs supplies one. Otherwise it falls back to the
release artist.

Rows with no playlist are skipped. Rows with a playlist but no `release_id`, a
failed lookup, or an empty Discogs tracklist are still exported as one
release-level fallback row, using the release title as the track name. The report
lists those fallback rows so you can review them before importing. Rows without
`release_id` are not sent to Discogs.

When run in an interactive terminal, the exporter shows row progress on `stderr`
with a same-line progress bar, row count, and percentage. Progress counts input
rows as the exporter scans them, including rows skipped because they have no
playlist. You can turn it off with `--no-progress`.

The report defaults to:

```text
reports/YYYY-MM-DD_HH-MM-SS_discogs_playlist_exporter.txt
```

The report contains summary counts, output file paths, playlist CSV row counts,
release changes by playlist, and review notes for uncertain rows. The terminal
summary prints the same release changes.

The exporter rewrites playlist master CSVs from the current mapped master each
time it runs. Before rewriting a playlist master, it compares the new rows with
the previous TuneMyMusic CSV in that playlist folder. Release changes appear
once per release, even when a release exports multiple track rows. For rows
without `Release Id`, the comparison falls back to artist and album names.

If an old playlist folder is no longer generated, the report lists its master
CSV releases as removed from the current export, but leaves the folder and file
in place. If a previous CSV cannot be read, or if it is missing the current
TuneMyMusic columns, the exporter skips the release-change comparison for that
file and writes a review note.

The exporter uses the shared Discogs token setup for uncached tracklists.
[Discogs authentication setup](#authentication-and-rate-limits)

The playlist tracklist cache defaults to:

```text
collection/cache/playlist-tracks.cache.json
```

It stores parsed tracklist data by `release_id`, including empty tracklists and
notes. It does not store raw Discogs API payloads. If the cache file has an
unsupported schema, the exporter stops and asks you to delete the old cache or
choose a new `--cache` path.

## Playlist splitter

`scripts/discogs_playlist_splitter.py` reads the playlist master CSVs under
`collection/playlists` and writes split CSVs in each playlist folder. Each split
uses the same TuneMyMusic columns as the playlist master.

Run it after the playlist exporter:

```bash
python3 scripts/discogs_playlist_splitter.py
```

For a playlist master like:

```text
collection/playlists/Techno/Techno.csv
```

the splitter writes files like:

```text
collection/playlists/Techno/splits/1-500.csv
collection/playlists/Techno/splits/501-932.csv
```

The file names use actual row numbers from the playlist master. By default,
existing split CSVs are treated as frozen. The splitter preserves them, writes
new split files for new release rows after the highest existing range, and warns
when an existing split's contents no longer match the current master rows for
that range. It does not rewrite mismatched frozen splits unless you ask for
regeneration.

Release rows are kept together when they fit within the configured row limit. By
default that limit is 500 rows. If one release has more rows than the configured
limit, that release can be split across files and the report includes a warning.

The splitter reads `config/workflow.json` by default and creates it with these
settings if it does not exist:

```json
{
  "max_rows_per_split": 500,
  "keep_release_tracks_together": true,
  "create_new_split_files_for_new_releases": true
}
```

`max_rows_per_split` sets the default split row limit. `--max-rows` overrides it
for one run.

When `keep_release_tracks_together` is `true`, the splitter keeps rows from the
same `Release Id` in the same split file when they fit within the row limit. Set
it to `false` to fill each split file up to the row limit, even if that splits a
release across files.

When `create_new_split_files_for_new_releases` is `true`, stable update mode
keeps existing split files unchanged and writes new split files after the highest
existing range. Set it to `false` to append new rows into the latest split file
until it reaches the row limit, then create later split files as needed. In that
mode, the latest split must still match the current master rows for its range. If
it does not, the splitter fails instead of rewriting possible manual edits or
stale data.

Unknown keys in `workflow.json` are rejected so spelling mistakes do not get
ignored.

To regenerate split files, pass a target:

```bash
python3 scripts/discogs_playlist_splitter.py --regenerate all
python3 scripts/discogs_playlist_splitter.py --regenerate Techno
python3 scripts/discogs_playlist_splitter.py --regenerate collection/playlists/Techno
python3 scripts/discogs_playlist_splitter.py --regenerate collection/playlists/Techno/Techno.csv
```

`all` regenerates every playlist folder with a master CSV. A named target can
match the folder name or the display playlist name after safe file-name cleanup.
A path target must point inside the playlist output directory and can point to a
playlist folder or its master CSV.

## Creating playlists with TuneMyMusic

The exporter and splitter only write local CSV files. To create the actual
playlist in Spotify, Apple Music, YouTube Music, TIDAL, or another destination
service, use TuneMyMusic's web transfer flow:

```text
https://www.tunemymusic.com/transfer
```

TuneMyMusic's [public transfer docs](https://www.tunemymusic.com/features/transfer)
list file upload as a supported source, with CSV among the supported file
formats. They also say transfers match tracks from playlist data such as title,
artist, album, and unique identifiers when present. The generated playlist CSV
includes `Track Name`, `Artist Name`, and `Album Name`, plus the local
`Release Id` audit column.

Use this flow for each split CSV:

1. Open `https://www.tunemymusic.com/transfer`.
2. Choose `Upload file` as the source.
3. Upload one file from a playlist `splits` folder, for example
   `collection/playlists/House/splits/1-500.csv`.
4. If TuneMyMusic shows a track review step, check that the track names and
   artist names look right before continuing.
5. Choose the destination music service and authorize TuneMyMusic for the
   account where the playlist should be created.
6. Choose whether to create a new playlist or add tracks to an existing one. For
   a new playlist, use the playlist folder name or the playlist label from the
   `Playlists` column.
7. Start the transfer.
8. At the end, review TuneMyMusic's missing-track list. Download its missing
   tracks CSV when available, then compare it with this tool's playlist export
   report to decide which tracks need manual cleanup.

Upload one split CSV at a time. For playlists with multiple split files, create
the playlist from the first split, then add the later splits to the same
destination playlist. TuneMyMusic controls destination-service authorization,
file-size limits, free-plan limits, matching behavior, and missing-track
reporting, so check its [FAQ](https://www.tunemymusic.com/help?faq=1) or plan
page if a large playlist is rejected or the site asks you to upgrade.

## How rows are merged

The script reads both files:

- the selected export is the new Discogs collection export.
- `--master` is the existing enriched CSV. It defaults to
  `collection/enriched-collection.csv` and is created if missing.

Rows are matched by `release_id`. Rows from the new export with an existing
`release_id` refresh that master row's export fields in place. Rows with a new
`release_id` are appended. Rows from the new export with a missing `release_id`
are skipped and listed in the report. Duplicate `release_id` values within the
same export are also skipped and reported after the first one is used.

Enrichment columns are not replaced during the merge, so existing `Style`,
`Genre`, notes, and timestamp values are preserved unless later enrichment work
changes them under the normal refresh rules.

Custom columns that already exist in the master are preserved. New export fields
are also kept in the output.

CSV and JSON outputs are written through a temporary file in the destination
folder and then replaced into place. That keeps normal successful writes from
partially overwriting the master file.

## How metadata is looked up

For each row that needs a style or genre, the script uses this order:

1. Discogs release API:

   ```text
   https://api.discogs.com/releases/<release_id>
   ```

2. Discogs master API, only when the release API returns a `master_id` and at
   least one requested field is still missing:

   ```text
   https://api.discogs.com/masters/<master_id>
   ```

The release endpoint is fetched once per uncached `release_id`. If the master
endpoint is needed, it is also fetched once and shared by style and genre
resolution.

If neither API response includes explicit style or genre data, the script leaves
the missing field blank and adds the release to the report.

The tool does not guess styles or genres from artist, title, label, format,
notes, or other collection fields.

## Authentication and rate limits

Discogs requires authentication for live API lookups. Generate a personal
access token and add it to `.env` in the directory where you run the command.
[Discogs Developer Settings](https://www.discogs.com/settings/developers)

```dotenv
DISCOGS_TOKEN="your-token"
```

A nonblank `DISCOGS_TOKEN` in the process environment takes precedence over
the file. Standalone commands with `--discogs-token` use that value when
supplied. For release playlists and Spotify track review, `--env-file` selects
the local credentials file. Cache-only runs and commands that work entirely
with local data can run without a token.

If a token is missing or Discogs rejects it with HTTP 401, the affected step
stops before replacing CSVs. Check which token source the command is using and
rerun with a valid token. The enricher retries cached lookup errors from earlier
runs.

Uncached lookups use a small safety margin below Discogs' rate limit. The
client starts at the documented limit of 60 requests per minute and adjusts
when it receives rate-limit headers.

Set a larger minimum delay when you want to be more conservative:

```bash
--request-interval-seconds 1.5
```

Uncached release lookups can run in parallel. The default is three workers:

```bash
--max-workers 3
```

Parallel lookup does not change CSV row order. The script fetches metadata in
worker threads, then applies the results back to rows in master CSV order before
writing the output file.

The default HTTP timeout is `30` seconds per request:

```bash
--timeout-seconds 45
```

The script retries failed HTTP requests up to three times. It waits longer after
server errors. For Discogs `429` rate limit responses, it uses `Retry-After`
when Discogs sends it and otherwise waits 65 seconds. Client errors that are not
rate limits stop retrying for that URL.

## Cache and report files

Unless you pass custom paths, the script writes the lookup cache under a
`cache` folder beside the output CSV and writes the report in `reports`.
With the default master path, the lookup cache is `collection/cache/processing.cache.json`.

- `cache/processing.cache.json` under the output CSV folder
- `reports/YYYY-MM-DD_HH-MM-SS_discogs_style_enricher.txt`

The cache stores release metadata lookup results by `release_id`, including
blanks and errors. This makes later runs faster and avoids asking Discogs for the
same release over and over. Cached error entries are retried on later runs.
Cached blank entries are reused because they record that Discogs did not provide
explicit metadata.

Each cache entry keeps style and genre values, lookup source, lookup status,
notes, master ID, and lookup time. The source is one of the lookup paths such as
`api_release` or `api_master`. The status is `filled`, `blank`, or `error`.
The cache uses a schema-versioned JSON structure and does not store raw Discogs
API payloads. Old flat style-only caches are not migrated; use the new default
cache path or delete the old cache if you explicitly point `--cache` at it.

The report is a plain text file with summary, file path, seen-terms, and manual
review sections. It summarizes the run:

- input export row count
- master row count before the run
- output row count
- appended row count
- filled style count
- filled genre count
- preserved style count
- preserved genre count
- blank or not sure count
- lookup error count
- output and cache paths
- refreshed existing release rows
- skipped export rows with missing or duplicate `release_id`
- release IDs left blank or not sure, with artist, title, which metadata fields
  are missing, and style or genre notes when present

## Seen Discogs terms

The enrichment script also keeps a local seen-terms sidecar file:

```text
collection/cache/collected.cache.json
```

This file records raw Discogs style and genre terms that have already appeared in
your enriched master. It is a term registry, not playlist config. It does not
store release IDs, collection history, playlist labels, or rules.

The default schema is:

```json
{
  "schema_version": 1,
  "record_type": "discogs_seen_terms",
  "styles": ["Deep House", "Disco", "House"],
  "genres": ["Electronic", "Funk / Soul"]
}
```

After each enrichment run, the script collects comma-separated terms from the
current output rows, compares them with the seen-terms file, writes newly seen
styles and genres into the report, then updates the file with the union of old
and current terms. Stored terms are sorted alphabetically so diffs stay stable.

On the first run, if the seen-terms file does not exist, the script creates it
from the current output terms, reports that the snapshot was initialized, and
lists every current term as new. Later runs report only terms that were not in
that saved snapshot.

If the seen-terms file exists but is malformed, the script fails clearly before
writing the enriched CSV or updating the sidecar. It does not reset the file.

Report examples:

```text
New Discogs terms since last seen-terms snapshot
------------------------------------------------
Styles:
- Acid Jazz
- Breaks

Genres:
- None
```

or, on first initialization:

```text
Seen terms snapshot
-------------------
- Initialized: collection/cache/collected.cache.json
- Styles tracked: 42
- Genres tracked: 8

New Discogs terms since last seen-terms snapshot
------------------------------------------------
Styles:
- Acid Jazz
- Breaks

Genres:
- Electronic
```

Use `--seen-terms PATH` to store this sidecar somewhere else. Use
`--no-seen-terms` for a run that should not read or update the sidecar.

New terms in the enrichment report are review prompts. Add a term to
`config/playlist-map.json` only when you want that raw Discogs term to create a
playlist label. Leaving a term only in `collection/cache/collected.cache.json`
just prevents repeated alerts for a term you have already reviewed.

## Refreshing existing metadata

By default, existing `Style` and `Genre` values are treated as user-approved data
and are not looked up again.

Use `--refresh-existing` when you want the script to replace existing style and
genre values:

```bash
python3 scripts/discogs_style_enricher.py --refresh-existing
```

This still uses the lookup cache. If the cache contains non-error results, those
cached results are reused.

## Exit codes

Each script prints a run summary at the end.

Handled runtime errors print a single `Error: ...` line to `stderr` and return
`1`. This includes file, directory, CSV, JSON, config, cache, validation,
Discogs authentication, and supported Spotify API failures for the scripts
that can hit those cases.

- `discogs_style_enricher.py` returns `0` when the run finishes without lookup
  errors.
- `discogs_style_enricher.py` returns `2` when the run finishes, but at least
  one lookup ended with an error status.
- `discogs_style_enricher.py` returns `1` for handled file, directory, processed
  export collision, validation, and Discogs authentication errors.
- `discogs_playlist_mapper.py`, `discogs_playlist_exporter.py`, and
  `discogs_playlist_splitter.py` return `0` on success and `1` for handled file,
  config, cache, input validation, and applicable Discogs authentication errors.
- `discogs_make_playlists.py` returns `0` when all configured workflow steps
  return `0`. Otherwise it returns the first nonzero step exit code and skips
  later steps.
- `dedupe_playlists.py` returns `0` when planning or apply finishes, and `1` for
  handled file, config, Spotify API, and safety validation errors.

Rows with blank lookup status are not treated as command failures. They mean the
script could not find explicit style or genre data and chose not to guess.
Argument parsing errors use Python `argparse` behavior, which prints usage text
and exits before the script's run summary.

## Full command reference

Combined workflow options:

```text
--export PATH
    Specific Discogs collection export CSV passed to the enricher.

--input-dir PATH
    Folder containing one Discogs export CSV passed to the enricher.

--processed-dir PATH
    Folder where default-folder exports are moved after enrichment.

--master PATH
    Enriched master CSV used by the enrichment, mapping, and export steps. When
    set, the mapper reads from and writes to this path, and the exporter reads
    from this path.

--config PATH
    Playlist map JSON passed to the mapper and configured release-playlist step.

--workflow-config PATH
    Workflow JSON config passed to both split workflows. Defaults to
    config/workflow.json when omitted.

--playlist-output-dir PATH
    Directory for normal per-playlist folders, master CSVs, and split CSVs.
    Configured output is written under PATH/release-playlists.

--enrichment-cache PATH
    Discogs style and genre lookup cache JSON passed to the enricher as
    --cache.

--tracklist-cache PATH
    Discogs tracklist lookup cache JSON passed to the normal exporter and
    configured release-playlist step.

--enrichment-report PATH
    Enrichment report path.

--mapping-report PATH
    Playlist mapping report path.

--playlist-report PATH
    Playlist export report path.

--split-report PATH
    Playlist split report path.

--release-playlist-report PATH
    Configured release playlist generation and cleanup report path.

--release-split-report PATH
    Configured release playlist split report path.

--release-publisher-report PATH
    Configured release playlist Spotify publisher report path.

--regenerate-splits TARGET
    Playlist folder/display name/path to regenerate, or all, passed to the
    splitter.

--publisher-config PATH
    Publisher JSON config. Defaults to config/publisher.json.

--publisher spotify|none
    Publisher override for the workflow. If omitted, the workflow uses
    default_publisher from the publisher config. The default config resolves to
    none, so both publishing stages are skipped. When resolved to spotify,
    configured release playlists publish in replace mode before the normal
    mapped-playlist publisher runs with its existing sync behavior.

--skip-publish-playlist
    Skip both configured and normal playlist publishing for this run. This is
    equivalent to --publisher none and cannot be combined with --publisher.

--publishing-dry-run
    Preview playlist publishing without creating or updating Spotify playlists.
    This only prevents external Spotify writes; configured local generation,
    splitting, and safe cleanup still run. When omitted, the resolved Spotify
    publishers can write changes.

--max-new-searches-per-run COUNT
    Maximum uncached Spotify searches per publisher run. Defaults to the
    Spotify publisher's 500-search cap. Use 0 for an uncapped publisher run.

--max-rows COUNT
    Maximum rows per split CSV, overriding workflow config.

--refresh-existing
    Ask the enricher to replace existing Style and Genre values.

--no-seen-terms
    Disable seen Discogs terms tracking in the enricher.

--no-progress
    Disable progress output in enrichment, normal and configured playlist
    export, and Spotify publishing.

--timeout-seconds SECONDS
    HTTP timeout per Discogs request for enrichment and normal and configured
    playlist export.

--request-interval-seconds SECONDS
    Minimum delay between Discogs requests for enrichment and normal and
    configured playlist export.

--max-workers COUNT
    Maximum concurrent uncached enrichment lookups.
```

Style enricher options:

```text
--export PATH
    Specific Discogs collection export CSV. If omitted, the script reads exactly
    one CSV from --input-dir. Explicit --export runs do not move the export to
    --processed-dir.

--input-dir PATH
    Folder containing one new Discogs export CSV. Defaults to export.

--processed-dir PATH
    Folder where default-folder exports are moved after successful runs.
    Defaults to processed.

--master PATH
    Existing enriched master CSV. Created if missing. Defaults to
    collection/enriched-collection.csv.

--output PATH
    Output enriched master CSV. Defaults to --master.

--report PATH
    Text report path. Defaults to
    reports/YYYY-MM-DD_HH-MM-SS_discogs_style_enricher.txt.

--cache PATH
    Lookup cache JSON path. Defaults to cache/processing.cache.json under the
    output CSV folder.

--seen-terms PATH
    Seen Discogs terms JSON path. Defaults to collection/cache/collected.cache.json.

--no-seen-terms
    Disable seen Discogs terms tracking for this run.

--discogs-token TOKEN
    Personal access token for live Discogs lookups. Defaults to DISCOGS_TOKEN
    in the process environment or .env.

--user-agent TEXT
    User-Agent sent to Discogs.

--timeout-seconds SECONDS
    HTTP timeout per request. Defaults to 30.

--request-interval-seconds SECONDS
    Minimum delay between Discogs requests. Defaults to header-aware throttling
    with no extra fixed delay.

--max-workers COUNT
    Maximum concurrent uncached Discogs lookups. Defaults to 3.

--refresh-existing
    Replace existing Style and Genre values instead of preserving them.

--no-progress
    Disable the interactive terminal progress bar.
```

Playlist mapper options:

```text
--input PATH
    Enriched Discogs master CSV. Defaults to collection/enriched-collection.csv.

--output PATH
    Output CSV. Defaults to --input.

--config PATH
    Playlist map JSON. Defaults to config/playlist-map.json.

--report PATH
    Text report path. Defaults to
    reports/YYYY-MM-DD_HH-MM-SS_discogs_playlist_mapper.txt.
```

TuneMyMusic playlist exporter options:

```text
--input PATH
    Playlist-mapped enriched master CSV. Defaults to
    collection/enriched-collection.csv.

--output-dir PATH
    Directory for per-playlist folders and master CSVs. Defaults to
    collection/playlists.

--report PATH
    Text report path. Defaults to
    reports/YYYY-MM-DD_HH-MM-SS_discogs_playlist_exporter.txt.

--cache PATH
    Discogs tracklist cache JSON. Defaults to
    collection/cache/playlist-tracks.cache.json.

--discogs-token TOKEN
    Personal access token for live Discogs lookups. Defaults to DISCOGS_TOKEN
    in the process environment or .env.

--user-agent TEXT
    User-Agent sent to Discogs.

--timeout-seconds SECONDS
    HTTP timeout per request. Defaults to 30.

--request-interval-seconds SECONDS
    Minimum delay between Discogs requests. Defaults to header-aware throttling
    with no extra fixed delay.

--no-progress
    Disable the interactive terminal progress bar.
```

Release playlist options:

```text
--from-config
    Rebuild every configured release playlist instead of creating one ad-hoc
    playlist. Cannot be combined with --name, positional release IDs, or
    --release-ids-file.

release_ids
    Ad-hoc Discogs release IDs to export. Values must be positive integers. You
    can also pass --release-ids-file.

--name TEXT
    Required in ad-hoc mode. The same name updates the same on-the-fly master
    CSV. The file path may be sanitized, but the publisher target keeps this
    exact name.

--release-ids-file PATH
    Ad-hoc text file containing release IDs separated by whitespace or commas.
    IDs from the file are appended after positional IDs, then deduped in order.

--config PATH
    Playlist map JSON config. Defaults to config/playlist-map.json.

--workflow-config PATH
    Workflow JSON config for configured splits. Defaults to
    config/workflow.json.

--output-dir PATH
    Playlist output root. Ad-hoc mode defaults to
    collection/playlists/on-the-fly; configured mode defaults to
    collection/playlists/release-playlists.

--report PATH
    Release playlist report path. Defaults to
    reports/YYYY-MM-DD_HH-MM-SS_discogs_release_playlist.txt.

--split-report PATH
    Configured release playlist split report path. In configured mode, the
    default is
    reports/YYYY-MM-DD_HH-MM-SS_configured_release_playlist_splitter.txt.

--max-rows COUNT
    Maximum rows per configured split CSV, overriding workflow config for one
    run.

--tracklist-cache PATH
    Discogs tracklist cache JSON. Defaults to
    collection/cache/playlist-tracks.cache.json.

--publisher-config PATH
    Publisher JSON config. Defaults to config/publisher.json.

--publisher spotify|none
    Publisher override. If omitted, the script reads default_publisher from the
    publisher config. Use none to write the CSV and report without publishing.

--publisher-report PATH
    Spotify publisher report path. Ad-hoc mode defaults to
    reports/YYYY-MM-DD_HH-MM-SS_publish_playlist.txt; configured mode defaults
    to reports/YYYY-MM-DD_HH-MM-SS_configured_release_playlist_publisher.txt.

--publishing-dry-run
    Preview Spotify playlist changes without creating or updating playlists.

--allow-partial
    With --from-config and Spotify publishing, replace eligible playlists with
    matched tracks and report unmatched and ambiguous rows after a complete pass.

--publisher-sync-mode append|replace
    Spotify sync mode. Ad-hoc mode defaults to append. Configured mode requires
    replace and rejects append.

--refresh-match-cache
    Recheck every generated playlist row with Spotify and update the local track
    match cache. Use with --publishing-dry-run to refresh local decisions without
    writing playlist changes to Spotify.

--match-cache PATH
    Spotify track match cache path. Defaults to
    collection/cache/spotify-track-matches.cache.json.

--env-file PATH
    Local env file for Discogs and Spotify settings. Defaults to .env.

--token-cache PATH
    Spotify token cache path. Defaults to config/cache/spotify-token.cache.json.

--reauthorize
    Force a fresh Spotify login before running the publisher.

--search-limit COUNT
    Spotify search result limit per album or track query. Defaults to 10.

--max-new-searches-per-run COUNT
    Maximum uncached Spotify searches per publisher run. Defaults to 500. Use 0
    for an uncapped run. Lower this value if Spotify throttles before the
    default cap.

--discogs-token TOKEN
    Personal access token for live Discogs lookups. Defaults to DISCOGS_TOKEN
    in the process environment or local env file.

--user-agent TEXT
    User-Agent sent to Discogs.

--timeout-seconds SECONDS
    HTTP timeout per Discogs request. Defaults to 30.

--request-interval-seconds SECONDS
    Minimum delay between Discogs requests. Defaults to header-aware throttling
    with no extra fixed delay.

--debug-log PATH
    Write sanitized release playlist debug logs to this path.

--no-progress
    Disable the interactive terminal progress bar.
```

Playlist dedupe options:

```text
--provider spotify
    Provider to dedupe. Defaults to spotify.

--apply
    Remove planned duplicate tracks from eligible provider playlists. Omit this
    flag for a dry run.

--playlists VALUE [VALUE ...]
    Dedupe one or more eligible playlists. Each value can be the local playlist
    label, Spotify target name, or Spotify playlist ID. Omit this flag to process
    every eligible playlist. Use --playlists for one selector too; --playlist is
    not supported.

--report PATH
    Dedupe report path. Defaults to
    reports/YYYY-MM-DD_HH-MM-SS_dedupe.txt.

--publisher-config PATH
    Publisher JSON config. Defaults to config/publisher.json.

--env-file PATH
    Local env file containing Spotify app settings. Defaults to .env.

--token-cache PATH
    Spotify token cache path. Defaults to config/cache/spotify-token.cache.json.

--reauthorize
    Force a fresh Spotify login before running dedupe.

--debug-log PATH
    Write sanitized playlist dedupe debug logs to this path.

--no-progress
    Disable the interactive terminal progress bar.
```

Playlist splitter options:

```text
--output-dir PATH
    Directory containing playlist folders. Defaults to collection/playlists.

--report PATH
    Text report path. Defaults to
    reports/YYYY-MM-DD_HH-MM-SS_discogs_playlist_splitter.txt.

--regenerate [TARGET]
    Regenerate split CSVs for a playlist folder/display name/path or all. If
    the option is present without a target, it regenerates all playlists. If
    omitted, the splitter uses stable update mode for all playlists.

--workflow-config PATH
    Workflow JSON config. Defaults to config/workflow.json, created with default
    values if missing.

--max-rows COUNT
    Maximum rows per split CSV. Overrides workflow config for one run.
```

Playlist config printer options:

```text
--config PATH
    Playlist map JSON. Defaults to config/playlist-map.json.
```

## Requirements

The tool uses only the Python standard library. Run it with Python 3.

The input CSV must use the standard Discogs collection export header. The script
requires these columns:

```text
Catalog#, Artist, Title, Label, Format, Rating, Released, release_id,
CollectionFolder, Date Added, Collection Media Condition,
Collection Sleeve Condition, Collection Notes
```

Extra columns are allowed. Duplicate headers are rejected. During an incoming
export merge, rows without a `release_id` value are skipped and listed in the
report. In an existing master row, missing `release_id` still prevents Discogs
metadata lookup for that row; missing style or genre fields are left blank and
marked with `missing release_id` notes.

## Tests

Install the locked development tooling after cloning the repository or when
`package-lock.json` changes:

```bash
npm ci --ignore-scripts
```

Run the Pylance-compatible type check and the unit tests with:

```bash
npm run typecheck
python3 -m unittest discover -s tests
```

Pylance and the command-line check both read `pyrightconfig.json`. The Pyright
version and its development dependencies are locked in `package-lock.json`, so
local checks and CI use the same checker. Pyright is a development tool; the
collection scripts still use only the Python standard library at runtime.

## Pre-commit hook

The repo has a tracked hook at `.githooks/pre-commit`. This checkout is
configured to use it with:

```bash
git config core.hooksPath .githooks
```

Before each commit, the hook checks staged project text files for trailing
whitespace and missing final newlines, runs Python syntax and type checks, and
runs the unit tests. Run `npm ci --ignore-scripts` first if the hook reports that
Pyright is not installed. The hook skips private workflow data folders such as
`collection`, `config`, `export`, `processed`, and `reports`.
