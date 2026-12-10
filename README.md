# carfindatron

carfindatron searches public dealer listings for specific cars, ranks them by what they would cost you to own and bring home, and writes a sortable HTML report for each vehicle. It keeps every scan in a local SQLite database, so repeated runs show price history, price drops and cars that have sold.

It currently searches for four vehicles:

| Profile | Vehicle | Listings |
|---|---|---|
| `crown` | Toyota Crown Platinum, 2025-2026 | certified pre-owned and new |
| `es300h` | Lexus ES 300h Luxury and Ultra Luxury, 2025 | certified pre-owned (L/Certified) |
| `es350h` | Lexus ES 350h, 2026-2027 | certified pre-owned and new |
| `es350e` | Lexus ES 350e, 2026-2027 | certified pre-owned and new |

Sources are Carfax, Toyota Certified and Lexus Certified inventory, and toyota.com and lexus.com new-car
inventory.

The 2026 ES is a different car from the 2025 ES 300h, so it has its own pages: new series codes in both
feeds, trims named Premium, Premium+ and Luxury, and no trim in the VIN. The hybrid and the electric are
searched separately because one price model across both would compare cars whose prices are set by different
things. All-wheel drive is part of the trim ("Premium+ AWD") for the same reason. The ES 500e and ES 500h are
not searched.

## Requirements

- macOS. Scheduling and notifications use launchd and macOS notifications.
- [uv](https://docs.astral.sh/uv/)
- Google Chrome, for the toyota.com and lexus.com new-car sources and for Carfax. It runs in a window placed off screen for about ten seconds per scan.

## Install

```
git clone https://github.com/unxmaal/carfindatron.git
cd carfindatron
uv sync
```

## Set your search location

Distances, delivery costs and the "nearest" figures are measured from a ZIP code you supply. Save it once:

```
uv run carfindatron --zip 10001 --save-zip
```

This writes `~/.config/carfindatron/config.json`. The `CARFINDATRON_ZIP` environment variable overrides it. Without a ZIP, the scanner stops with an error.

## Run a scan

```
uv run carfindatron --open
```

A scan fetches each vehicle in turn, and the two browser-driven new-car sources are most of the time it takes. It prints a summary per vehicle in the terminal and writes the reports to `~/.local/share/carfindatron/`:

- `report.html`: the first vehicle (the Crown)
- `report-crown.html`, `report-es300h.html`: one page per vehicle, linked to each other by tabs at the top

Common variations:

```
uv run carfindatron --profiles es350h            # one vehicle
uv run carfindatron --sources toyota             # skip the browser-based new-car sources
uv run carfindatron --report-only --open         # rebuild the pages from the last scan, no fetching
```

## Adding Carfax

Carfax blocks plain requests, so it is not part of a normal scan. It answers from inside a browser session, and this adds it to the scan you ran last:

```
uv run carfindatron --augment --sources carfax,carfax_new --open
```

A Chrome window opens off screen, loads carfax.com to establish a session, and fetches about 40 pages of listings over half a minute. The rows join the last run rather than starting a new one, so the report shows everything merged. The session is kept in its own Chrome profile under `~/.local/share/carfindatron/`, so later runs start already trusted.

Carfax is where dealer fees, lot dates and Carfax's own value estimate come from, and it adds roughly a fifth of the new-car listings. It is not needed for certified cars, which Toyota and Lexus Certified cover on their own.

If a challenge appears, the window comes to the front and waits for you to clear it, then carries on. Run it yourself rather than from a schedule: it needs a browser, and a site that blocks automated requests can escalate to blocking your address.

## Reading the report

The top of each page shows headline numbers (median price, lowest price, nearest car, the car furthest under market value), a price trend across scans, and a chart comparing each state's prices with the national market.

The table has one row per car. Click a column header to sort; click it again to reverse. The line above the table says what it is sorted by, and "cheapest effective cost first" restores the default.

| Column | Meaning |
|---|---|
| Effective cost | Price, plus a charge for odometer miles at the market's per-mile rate, plus the dealer's fees, plus the cost of getting the car home. Lower is better. A star marks a car no other car of the same trim beats on price, miles and distance at once. |
| Price | The lowest asking price found. Smaller lines show MSRP and the price on other sites when they differ. |
| Offer | A suggested opening offer and a fair-price estimate, with an out-the-door target. Hover for how it was worked out. |
| Miles, Distance | Odometer miles, and miles from your ZIP with the cost of getting the car home. |
| Fees | Dealer fees you would likely pay. A red "to fight" tag means an optional package, a questionable charge or a high doc fee; hover for the itemized list. A `*` means the fee was not on the listing and is estimated. |
| Days listed | Days since the dealer acquired or first listed the car. A `*` means no dealer date was available and the count starts from the first scan that saw the car. |
| Car | Year, trim, new or CPO, and prior use (personal, lease, fleet, rental, commercial). Rental and commercial cars are tagged in red, lease returns in green. A red "probably sold" tag marks a listing with no photographs at all after a month or more on the lot, which is what a record nobody maintains looks like; hover for the reasons. |
| vs model | Asking price minus what the market model expects for that trim, year and mileage. Negative is cheaper than the market. A "deal" tag marks cars well under. |
| Leverage | Signs that the dealer has room to move on price. Hover for the reasons. |
| History | Price over past scans, with the change since the last scan. |
| Color | Paint and interior. A black band on the swatch marks a two-tone car with a black roof. |
| Dealer | Opens the listing. The smaller "dealer inventory" link opens the dealer's own inventory page as a fallback. When only the dealer page is available, the VIN is shown so you can find the car there. |

### Filters

Above the table: condition (new or CPO), trim, mileage range, maximum distance, whether to hide cars with an accident or damage report, and whether to hide cars that look sold. **Exclude…** opens checkboxes for prior use, exterior color, roof and interior. Exclusions are remembered in your browser.

The ES 300h page opens filtered to Luxury and Ultra Luxury between 10,000 and 25,000 miles. A vehicle whose
trim lineup is still new names no favourite trims, so its page opens on every trim and its headline figures
and notifications cover all of them.

## Listings that are not really for sale

Toyota's national certified inventory does not retire a record when a dealer stops maintaining it, so cars that have been sold can sit in the feed for months. One had been the cheapest car in this report for six weeks: sold in April, and cheap only because its price stopped tracking the market when the dealer moved on. Effective cost is what the report sorts by, so a listing like that goes straight to the top and stays there.

The dealer's photographs are what gives it away. A certified Crown carries about 30 photos; a car with none has either just arrived or been abandoned, and how long it has been on the lot tells you which. So a listing with no photographs at all after `--phantom-days` on the lot is treated as sold: left out of the ranking and the headline figures, hidden behind a filter in the report, and listed separately at the end of the terminal summary with the reasons, so nothing disappears without saying so.

Dates and prices are no help here. A dealer record's own "last updated" timestamp follows the acquisition date within a day, and four fifths of cars never change their asking price or odometer reading between scans, so neither says anything about whether a car is still for sale.

## How far away is too far

Within 200 miles of your ZIP, getting the car home costs nothing (you drive over). Beyond that, the report prices a remote purchase: open-carrier shipping at $350 plus $0.60 per mile (minimum $500) and a $200 independent pre-purchase inspection. Change these to match a quote you receive:

```
uv run carfindatron --free-radius 150 --ship-base 400 --ship-per-mile 0.70 --inspection 250
```

`--per-mile` sets the charge per odometer mile. By default it is the rate the market applies in the current scan.

## Daily runs

```
./scripts/schedule.sh install          # daily at 07:15
./scripts/schedule.sh install 06:30    # another time
./scripts/schedule.sh status           # schedule, last result, number of runs
./scripts/schedule.sh run              # run now
./scripts/schedule.sh remove
```

Scheduled runs post a macOS notification when a car in the focus trims appears or drops in price, or when a source fails. A source that keeps failing says how long it has been down ("17 runs running") in the notification, the terminal summary and the report's banner, so an outage does not read the same on day 17 as on day 1. A Mac asleep at the scheduled time runs the scan when it wakes. Output goes to `~/.local/share/carfindatron/daily.log`.

## Options

| Option | Default | Effect |
|---|---|---|
| `--zip`, `--save-zip` | from config | Search origin; `--save-zip` stores it |
| `--profiles` | all | Vehicles to scan: `crown`, `es300h`, `es350h`, `es350e` |
| `--sources` | `toyota,toyota_new,lexus_new` | Add `carfax`, `carfax_new` with `--augment` |
| `--augment` | off | Add the fetched sources to the last run instead of starting a new one |
| `--free-radius` | 200 | Miles you would drive to collect a car |
| `--ship-base`, `--ship-per-mile`, `--ship-min` | 350, 0.60, 500 | Shipping estimate beyond the radius |
| `--inspection` | 200 | Pre-purchase inspection for a remote purchase |
| `--per-mile` | market rate | Charge per odometer mile |
| `--typical-fee` | 448 | Doc fee assumed when no listing in the scan carries one |
| `--phantom-days` | 30 | Days on the lot after which a listing with no photographs is treated as sold |
| `--db`, `--html` | `~/.local/share/carfindatron/` | Database and landing page locations |
| `--report-only` | off | Rebuild pages from the last scan |
| `--open` | off | Open the report when done |
| `--notify` | off | Notify on new cars and price drops |

## Limits

The offer, leverage and market-model figures are estimates from public listings. No sale prices go into them. Fees missing from a listing are estimated, and delivery costs use typical market rates. Ask dealers for an itemized out-the-door price in writing before relying on any figure here.
