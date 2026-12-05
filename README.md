# CarScout

A free Windows desktop app for finding used cars, comparing prices and evaluating deals.

## Download

[CarScout.exe](https://github.com/3AYZE/CarScout/releases/download/rolling/CarScout.exe) · [Releases](https://github.com/3AYZE/CarScout/releases)

Run the portable EXE from a writable folder. Check for updates in **Settings**.

## Features

- Search vehicle listings and compare verified MSRP, mileage and depreciation.
- Filter by price, condition, history and vehicle specifications.
- Import Facebook Marketplace listings manually or detect individual listing links with the optional Chrome/Edge connector.
- Save cars, sort results and update the pricing catalog.
- Missing or unverified values are shown as `-`.

## Development

Requires Python 3.11+ with Tkinter.

```sh
python -m pip install -r requirements.txt pytest
python CarScoutFree.pyw
python scripts/run_regression.py
```

Windows and Linux tests run in GitHub Actions. The Windows release workflow builds and tests the portable EXE before publishing it from `main`.

## Notes

Listing availability, seller claims and MSRP references require verification. Catalog data and saved settings are kept separately from the executable in `%LOCALAPPDATA%\CarScoutFree`. Updates verify the executable checksum and preserve saved data. The EXE is unsigned. Private repository access is required for downloads and updates while the repository remains private.

[Getting started](docs/first-run.md) · [Marketplace](docs/marketplace-import.md) · [Data sources](_internal/DATA_SOURCES.txt)
