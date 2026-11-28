# CarScout Free

A local Windows desktop tool for researching used-car listings and comparing their prices with original and recent-model MSRP references. No paid API, subscription, AI service, or application-imposed search quota is required. External sources may be inaccessible or incomplete.

## Run

Requires Python 3.11+ with Tkinter. Install dependencies with `python -m pip install -r requirements.txt`, then double-click `CarScoutFree.pyw` (or run `python CarScoutFree.pyw`). On Windows, data is stored in `%LOCALAPPDATA%\CarScoutFree`.

The repository includes a starter snapshot of 979 source-linked pricing records from 16 brands, mostly recent model years. They are imported as reference values, not independently verified manufacturer quotes. Historical MSRP remains incomplete.

Use Settings → Update pricing catalog to update free datasets; a Trimslate CSV can also be imported. The app retains the last valid source when a download fails. See `_internal/DATA_SOURCES.txt` for attribution. A catalog MSRP is not a dealer offer or a vehicle-specific sticker price. Missing evidence remains unknown; approximate references cannot independently justify a confident purchase recommendation.

## Develop and test

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
```

Offline tests exercise parsing, catalog lookup, drivetrain and hybrid matching, scoring, safety, and persistence. Live marketplace availability and complete historical MSRP coverage are not guaranteed. Never commit user databases, logs, or personal settings.

## Pricing integrity (v0.25)

Catalog references reject incompatible known drivetrains and fuel types. Unknown configuration details may reduce confidence, and a newer incompatible record does not hide a usable recent-model reference. Explicit fuel configurations have separate cache keys; older generic references are not silently reused for an identified hybrid or EV. Invalid local import rows are ignored, and an empty/invalid replacement does not overwrite the last valid source. These changes improve matching integrity, not the number of historical source records. Live provider and Windows GUI validation remain separate tasks.

## v0.26 — Historical pricing

Added 49 historical manufacturer-published base MSRP configurations for the 2022–2024 Civic sedan/hatchback, 2022–2023 CR-V and 2022–2024 Sentra. Source release URLs accompany every table; prices represent published snapshots, not every midyear revision or actual sticker. Civic hatchback and sedan are identified separately. Local asking-price estimates deduplicate peers by VIN (or listing URL when VIN is missing) and separate recognized fuel types.

Run `python tests/live_source_probe.py` for a one-page network diagnostic for each supported marketplace and the public Trimslate CSV. This is a diagnostic, not a guaranteed inventory or coverage test; unavailable or zero parsed results are not reported as a pass. The probe does not modify the local catalog or saved vehicles and does not use browser fallback.

## Windows EXE and optional updates

Download **CarScout.exe** once from [the rolling Windows download](https://github.com/3AYZE/CarScout/releases/tag/rolling). It bundles Python and dependencies. Put it in a user-writable folder before running. In Settings → App updates → Check for updates, review the offered version and confirm download/restart. No automatic installation without consent. The updater checks file size, SHA-256 and Windows executable header, keeps the old executable during replacement, and attempts rollback if the new app does not confirm startup. User databases and preferences remain under the existing local data directory. The binary is not Authenticode signed.

The source repository is private; GitHub access is necessary to download, and update checks may request a fine-grained read-only Contents token, which is never saved by CarScout. Alternatively set CARSCOUT_GITHUB_TOKEN for the current session. Do not distribute personal tokens. A public download feed requires a separately authorized public distribution location.

Maintainers: the Windows rolling workflow builds, tests, and replaces CarScout.exe and update.json on the same rolling release automatically on pushes to codex/catalog-reliability-v024. No new release is needed for each update. Build numbers increase automatically; update.json is uploaded last. After migrating development to main, change the workflow branch filter to main rather than publishing from two branches. The build stays on the current development branch for now.

The packaging workflow also exercises frozen executable replacement, startup confirmation, and a preserved settings sentinel in an isolated database before updating the rolling assets. This checks installation mechanics using two copies of the same built binary; it does not prove future migrations or every Windows configuration.

**Private-repository fallback:** GitHub returned HTTP 403 when the workflow attempted the initial release. The verified Windows artifact is retained for 90 days; the app can discover the newest successful Windows workflow and install its checksum-validated executable without creating any release. The private repository requires a fine-grained read-only token with Contents and Actions access. To enable the non-expiring rolling release, the repository owner may add an Actions secret named CARSCOUT_PUBLISH_TOKEN with Contents write access for this repository. Without this secret the workflow tries its normal token, and a release publication failure does not invalidate the verified artifact. Do not put the publishing token into the app. Artifacts expire; the permanent release is preferable for long-term availability.

## v0.28 — Deal screening and compact results

Search excludes used cars with insufficient discounts versus configuration-matched current MSRP, recent high-mileage used cars at/above verified original trim MSRP, and cars more than 10% above comparable asking prices when at least three distinct peers support the estimate. For an unknown trim, an approximate model starting price only screens obvious near-new prices at 20,000+ miles (5% margin, or 10% when original MSRP also supports the warning). This is a conservative screening heuristic, not a verified new dealer quote; known premium trims are not rejected solely against base MSRP. Missing data stays unknown and is shown as a dash, not zero; price provenance and detailed diagnostics remain available. Saved cars are not deleted by the search filter. Price enrichment removes newly disqualified rows and refills results from the candidate pool.

## v0.29 — Deal quality and cleaner search

Separates Ranger Raptor and other named performance families; prevents stale/variant-mismatched new MSRP and weaker reference overwrites; prefers a recent matching trim over a newer model-base value. Mileage-adjusted price screening uses continuous thresholds with a capped age adjustment (screening policy, not a universal depreciation curve). Main table: six columns with price-only value labels and neutral rows; history and sources remain in details. Background research: six configurations per deliberate search, one at a time, no browser fallback, existing retry/cache policies. Added 11 launch MSRP configurations for 2024 Honda HR-V and 2025 Kia K5 with manufacturer release URLs. Historical coverage remains incomplete.

## v0.30 — General-purpose vehicle search

New users start with neutral brand preferences, no preset city, and unrestricted vehicle selections. Existing local preferences and saved vehicles remain. Brand/model selectors include more mainstream, luxury, exotic and legacy makes. Category, body style, fuel, drivetrain and transmission filters use explicit listing fields and conservative local model-family hints. Unknown attributes do not satisfy explicit filters; model coverage is not exhaustive and sport appearance trims alone are not performance vehicles. TrueCar brand/model and body searches use targeted paths; broad sports searches rotate a bounded set of known performance families; other providers receive search keywords and all results are filtered locally. Source availability varies. Existing poor-value filtering stays enabled. App remains free and updates through the same rolling EXE.

## v0.31 — Owned MSRP catalog and stable appearance

`_internal/app/catalog_owned/msrp.csv` contains 212 migrated and researched published pricing snapshots, including 18 new 2022–2024 Subaru Forester trim entries and 32 new 2021–2024 Nissan Rogue trim/drivetrain entries. Each row has a source URL, scope, currency, date checked, optional publication date, and destination basis (unknown is explicit). Existing snapshots are migrated without a fresh source audit. The app indexes the CSV in a separate transactional SQLite database; invalid, conflicting or older catalog revisions are rejected. Increment the revision on every changed CSV row before committing; data-only commits do not trigger a Windows EXE build. The existing private GitHub channel requires read-only Contents access for catalog downloads; use Settings → Catalog access or the session environment variable. The current API import limit is 1 MiB; shard by brand before reaching it. Third-party offline seeds remain available, Trimslate is manual-only. The preview uses a fixed-width scroll container, and Light/Dark theme selection persists. Windows regression test exercises two window sizes and theme changes; manual DPI and visual review still required.

## v0.32 — Screenshot-driven historical coverage

Owned catalog revision 3 contains 297 records (+85), covering additional Honda Accord/HR-V/Civic, Infiniti QX60, Volkswagen Tiguan/Taos, Mitsubishi Eclipse Cross, Nissan Kicks, Toyota RAV4 hybrid and Mazda CX-90 configurations. Published model-year MSRP snapshots are not individual vehicle window-sticker prices or necessarily launch-day prices. Secondary publisher MSRP references are labeled close rather than verified. Existing trim-unknown results remain starting-price references. 4MOTION/4MATIC/S-AWC drive aliases are supported. New installations default to Dark; explicit existing theme settings are preserved. Historical coverage remains incomplete.

## v0.33 — Screenshot catalog expansion and bundled data refresh

Catalog revision 5 contains 512 MSRP records (+85 sourced configurations). Includes all revision 4 records directly in the executable, so users without private GitHub credentials can use the new catalog offline. Adds narrow listing aliases for Wrangler Unlimited 4xe, Civic Si, CR-V hybrid trim ordering, duplicated GLA and transmission/drivetrain suffixes for selected Toyota/Mazda listings. Prices are published snapshots, not VIN-specific factory sticker totals. Missing configurations remain unverified; cab/engine/body variants are not stripped indiscriminately.

## v0.34 — Catalog revision 6

655 owned MSRP records, adding 143 source-linked configurations across Jeep, Audi, Chrysler, Cadillac, Land Rover, Nissan, Subaru, Volkswagen and Lexus. Manufacturer launch tables and explicitly differentiated trim references are used; Audi Club reproduced tables and other secondary sources remain approximate. Destination charges are excluded where confirmed, with explicit subtraction noted for Lexus NX and Jetta. No paid dependencies. Existing 512 records retained, with new catalog bundled offline.

## v0.35 — Lightweight runtime

Corrected the invalid Crosstrek PHEV trim label in catalog revision 7 (655 records retained). Catalog errors identify the exact row. The owned catalog caches up to 256 immutable model-family query results, invalidated atomically on replacement. Photos debounce selection, use a two-worker executor, resize outside Tk, and cache only bounded display-size thumbnails (48 entries, 8 MiB cap). Search result refreshes are throttled to 600 ms. PyInstaller no longer collects every pypdf submodule/data file; frozen PDF parsing is smoke-tested, and existing one-file portable distribution is preserved. Actual EXE size and end-to-end UI performance must be checked after the build.

## v0.36 — Manufacturer MSRP audit (revision 8)

Re-audited 78 of 655 owned rows against actual US manufacturer pricing releases; 9 changed to earlier documented prices. The audit ledger at `docs/msrp-audit-2026-11-28.csv` records prior price, official price, publication date, destination basis and URL. Remaining 577 rows are not newly re-audited. Original MSRP means the earliest model-year/trim table located, not the VIN-specific window sticker; later dated official snapshots may differ. Secondary and bulk data must not be labeled manufacturer-audited unless the matching year, model, trim, powertrain, drivetrain and price basis are directly confirmed. Never impute missing MSRP. Public bulk datasets require verified reuse rights and separate staging; no bulk import in this revision. Source-audited corrections update equal-confidence legacy owned cached values while preserving independent stronger evidence. No new heavy dependencies.

## v0.37 — Sortable results and historical-price estimates

695 owned configurations, 40 new source-linked rows. Toyota's 2025 Camry launch table and Jeep's 2023 Rubicon anniversary announcement are manufacturer sources; other new references remain approximate. Historical trim MSRP alone supports only explicitly estimated value labels, never a verified new-car comparison. Base-only data stays unverified. Every visible table heading toggles stable sorting; missing prices are last in either direction; selection and background refresh preserve the sort. No new dependencies. Trimslate's public CSV remains supported; the prior live import had no usable MSRP, and no comprehensive recent US-market free licensed bulk MSRP file has been verified.
