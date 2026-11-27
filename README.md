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
