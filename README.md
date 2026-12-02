# CarScout Free

A local Windows desktop tool for researching used-car listings and comparing asking
prices with configuration-matched MSRP references. No paid API, subscription, AI
service, or application-imposed search quota is used. External sources may be
inaccessible, incomplete, or slower than the interface.

## Run

Requires Python 3.11+ with Tkinter. `python -m pip install -r requirements.txt`, then run
`CarScoutFree.pyw`. On Windows, data lives in `%LOCALAPPDATA%\CarScoutFree`.

## Windows EXE

The repository page lists one published release, **CarScout — Windows download**
(tag `rolling`), whose assets are `CarScout.exe` and `update.json`. Download
[CarScout.exe](https://github.com/3AYZE/CarScout/releases/download/rolling/CarScout.exe)
once and put it in a user-writable folder. It bundles Python and its dependencies
(about 26 MiB). In Settings → App updates → Check for updates, review the offered
build and confirm. The updater validates size, SHA-256 and the executable header,
keeps the previous executable, and rolls back if the new build does not confirm
startup. Saved cars and settings live outside the executable and survive updates.
The binary is not Authenticode signed.

The repository is private, so downloading and update checks need GitHub access; a
fine-grained read-only Contents token can be supplied for the session through
Settings → Catalog access or `CARSCOUT_GITHUB_TOKEN`. It is never saved. The
Windows workflow on `codex/catalog-reliability-v024` builds, tests, smoke-tests and
replaces the same rolling release on every code push; catalog-only commits do not
rebuild the executable. A superseded build does not overwrite a newer publication.

## Pricing integrity

* Published model-year MSRP is a reference snapshot, not a dealer offer, a specific
  VIN window sticker, or a guaranteed launch price.
* Original MSRP, current new-model MSRP, a nearby new-car asking price, and a used
  asking price are kept as separate fields and labelled separately.
* Missing or unverified values display as `-`. Nothing is imputed, interpolated, or
  filled from a weaker source to look complete.
* Unknown history is never treated as clean history. A missing accident or title
  record reduces confidence and asks for verification instead of awarding credit.
* A used car is not recommended as good value unless a configuration-compatible
  reference shows a discount proportional to its age and mileage. Close-to-new asking
  prices are screened out rather than ranked.
* Source, confidence (`verified`, `close`, `model base`) and URL accompany every price
  the interface shows.

## Search and evaluation

TrueCar, Cars.com and Autotrader are queried directly with no browser automation, and a
bounded public-web pass adds independent dealer inventory. Duplicate listings are merged
by VIN (or listing URL) and retain every source link. Local comparable asking prices are
computed only from fresh, clean-title, no-damage peers of the same configuration, and are
labelled as asking-price estimates.

## Data updates

Settings → Update pricing catalog refreshes CarScout's own sourced snapshot CSV and, on
request, the MIT-licensed Car Catalog dataset. A Trimslate (CC BY 4.0) CSV can be
imported manually. Catalog updates never require a new executable, and a failed or empty
download never replaces the last valid data. See `_internal/DATA_SOURCES.txt`.

## Develop and test

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
python tests/live_source_probe.py   # optional one-page network diagnostic
```

CI runs the suite on Windows and Linux, then builds, smoke-tests and replaces the rolling
Windows executable. Frozen builds also exercise update replacement, startup confirmation
and preservation of a settings sentinel in an isolated database.

## v0.39 — Matching coverage, table performance, saved-library sorting

* Vehicle identity now recognizes 59 makes and more than 600 model families, including
  Fiat and Smart, Nissan Rogue Sport/Xterra/Juke, Volkswagen Passat/CC/Beetle, Toyota
  C-HR, Kia Rio/Stinger/Cadenza, Mitsubishi Lancer, Honda Clarity/Insight and many legacy
  families that previously fell through to a raw first-word guess. Common make aliases
  (`Chevy`, `VW`, `Mercedes`) resolve to their canonical manufacturer.
* Model-name splitting no longer miscounts normalized words, so ampersand and hyphenated
  families (`Town & Country`, `CR-Z`, `C-HR`, `Golf SportWagen`) keep their trim instead
  of losing it or absorbing the next model word.
* Model-lifecycle hints now cover 57 discontinued US models, so a retired nameplate stops
  being compared with a current new-car price it no longer has.
* Every visible table column sorts both ways, and missing values stay at the bottom in
  either direction. The Saved library is now sortable on all six columns, keeps its
  selection while sorting, and refreshes in place.
* Result rendering tracks the displayed order locally instead of rescanning the Tk table
  for every row, and skips rewriting rows whose values did not change. Sorting and
  selection survive background price research.
* Vehicle reference rows are cached per session (2,048 entries, cleared on every write),
  removing up to four SQLite connections and JSON parses per listing per re-score.
* Saved-state is held in memory instead of re-reading and re-parsing the saved library on
  every selection, and the inventory cache is written from a worker thread so a completed
  search cannot stall scrolling or the window.
* Startup paints before parsing the bundled catalog for its row count.
* Public-web discovery is capped at eight candidate dealer pages per search.
* No new dependencies. No fabricated prices: unverified configurations still render `-`.

Historical coverage remains incomplete. This release does not add unverified price rows;
it raises the share of real listings that match an already-sourced record.
