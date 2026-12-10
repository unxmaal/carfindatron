"""Scan Carfax, Toyota/Lexus Certified and toyota.com for each vehicle profile, store every listing, and report."""

import argparse
import contextlib
import json
import os
import sys
import webbrowser
from datetime import date
from pathlib import Path

from . import analysis, report, sources, store
from .profiles import CROWN, PROFILES

HOME = Path.home() / ".local/share/carfindatron"
CONFIG = Path.home() / ".config/carfindatron/config.json"
CARFAX_PROFILE = HOME / "chrome-carfax"
# Carfax needs a browser session, so it is not in the scheduled run; fetch it on demand with --augment.
DAILY_SOURCES = tuple(n for n in sources.SOURCES if n not in sources.BROWSER_SOURCES)


def configured_zip(env=None, config=None):
    """The search origin lives outside the repository: $CARFINDATRON_ZIP, else ~/.config/carfindatron/config.json."""
    env = os.environ if env is None else env
    config = CONFIG if config is None else config
    if env.get("CARFINDATRON_ZIP"):
        return env["CARFINDATRON_ZIP"]
    try:
        return json.loads(Path(config).read_text()).get("zip")
    except (OSError, ValueError):
        return None


def carfax_session():
    """The browser Carfax needs. A seam: tests replace it so no suite ever launches Chrome."""
    return sources.CarfaxSession(CARFAX_PROFILE)


def scan(con, zip_code, profiles, names, get_for=None, into=None):
    """Fetch the named sources for each profile. With `into`, the rows join that existing run and the sources
    that succeeded stop counting as failures, so an on-demand source supplements a run instead of replacing it."""
    listings, errors, resolved = [], [], []
    dealers = store.load_dealers(con, zip_code)
    for prof in profiles:
        for name in prof.sources:
            if name not in names:
                continue
            label = f"{prof.key}:{name}"
            try:
                get = get_for(name) if get_for else None
                listings += sources.SOURCES[name](zip_code, prof, dealers=dealers, **({"get": get} if get else {}))
                resolved.append(label)
            except Exception as e:
                # A source blocked partway through still hands back the pages it got, but it has not recovered,
                # so it keeps its error and its failure streak.
                listings += getattr(e, "listings", None) or []
                errors.append([label, f"{type(e).__name__}: {e}"])
    store.save_dealers(con, zip_code, dealers)
    if into is not None:
        return store.augment_run(con, into, listings, resolved, errors), errors
    if not listings:
        return None, errors
    return store.record_run(con, zip_code, listings, errors), errors


def build(con, run_id, profile=CROWN, per_mile=None, delivery=analysis.Delivery(),
          typical_fee=analysis.TYPICAL_DOC_FEE, phantom_days=analysis.PHANTOM_MIN_DAYS):
    run = dict(con.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
    cars = store.merged(con, run_id, profile.key)
    gone = store.status(con, run_id, cars, profile.key)
    per_mile_source = "flag" if per_mile is not None else "market"
    if per_mile is None:
        per_mile = analysis.market_per_mile(cars)
    model = analysis.fit(cars)
    states = {k: analysis.by_state([c for c in cars if not k or c["condition"] == k]) if model else []
              for k in ("", "cpo", "new")}
    analysis.rank(cars, per_mile, delivery, typical_fee)
    hist = store.price_history(con)
    cuts = store.source_cuts(con, run_id)
    today = date.fromisoformat(run["ts"][:10])
    for c in cars:
        c["history"] = hist.get(c["vin"], [])
        c["cut"] = cuts.get(c["vin"], 0)
        c["days_from_scan"] = not c.get("listed_since") and bool(c["history"])
        if c["days_from_scan"]:
            c["listed_since"] = c["history"][0][0][:10]
        since = sources.iso_date(c.get("listed_since"))
        c["listed_since"] = since
        c["days"] = (today - date.fromisoformat(since)).days if since else None
    analysis.phantom_signals(cars, store.vin_observations(con, profile.key), phantom_days)
    analysis.leverage(cars, model and model["sigma"])
    analysis.fee_flags(cars)
    analysis.targets(cars, analysis.new_discount(cars, profile.focus))
    home = next((c["state"] for c in sorted(cars, key=lambda c: c["distance"])), "")
    errors = [e for e in json.loads(run["errors"]) if ":" not in e[0] or e[0].startswith(profile.key + ":")]
    runs_failed = store.source_failures(con, run_id)
    failures = {e[0]: runs_failed[e[0]] for e in errors if runs_failed.get(e[0], 0) > 1}
    return {"zip": run["zip"], "run": {"ts": run["ts"], "errors": errors, "failures": failures},
            "profile": {"key": profile.key, "title": profile.title, "focus": list(profile.focus),
                        "has_new": any(s.endswith("_new") for s in profile.sources), "miles": profile.miles,
                        "sources": report.source_labels(profile),
                        "nav": [{"key": p.key, "title": p.title, "href": f"report-{p.key}.html"} for p in PROFILES.values()]},
            "cars": cars, "gone": gone, "model": model, "states": states, "trend": report.trend(con, profile),
            "home_state": home, "weights": {"per_mile": per_mile, "per_mile_source": per_mile_source, **analysis.asdict(delivery)}}


def focus_cars(payload, clean=False):
    """The focus-trim cars worth ranking. Listings that look sold are left out: one had been the cheapest car
    in the report for six weeks, and it was cheap because its price stopped tracking the market in April."""
    focus = payload["profile"]["focus"]
    return [c for c in payload["cars"] if (not focus or c["trim"] in focus) and not c.get("phantom")
            and not (clean and c.get("accident"))]


def text(payload, top=25):
    plat = sorted(focus_cars(payload), key=lambda c: c["cost"])
    head = (f"  {'eff cost':>8} {'price':>8} {'offer':>8} {'miles':>7} {'dist':>5} {'deliver':>7} {'fee':>5} {'vs model':>9} {'days':>5} {'lev':>3}  "
            f"{'cond':4} {'yr':4} {'change':11} dealer / location")
    lines = [f"== {payload['profile']['title']} ==", head, "-" * 110]
    for c in plat[:top]:
        vs = f"{c['resid']:+,}" if "resid" in c else ""
        days = "" if c["days"] is None else str(c["days"])
        flag = " ACCIDENT" if c["accident"] else ""
        lines.append(f"{'*' if c['pareto'] else ' '} {c['cost']:>8,.0f} {c['price']:>8,} {c['offer']:>8,} {c['miles']:>7,} "
                     f"{c['distance']:>5,} {c['delivery']:>7,} {c['fee']:>5,} {vs:>9} {days:>5} {c['leverage']:>3}  {c['condition']:4} {c['year']:<4} "
                     f"{c.get('status', ''):11} {c['dealer']} / {c['city']}, {c['state']}{flag}")
    if len(plat) > top:
        lines.append(f"  ... {len(plat) - top} more in the report")
    n_new = sum(c["condition"] == "new" for c in plat)
    focus = payload["profile"]["focus"]
    lines.append(f"\n{' / '.join(focus) if focus else 'every trim'}: {len(plat) - n_new} CPO, {n_new} new. "
                 f"{len(payload['cars'])} stored this run.")
    ghosts = sorted((c for c in payload["cars"] if c.get("phantom") and (not focus or c["trim"] in focus)),
                    key=lambda c: c["cost"])
    if ghosts:
        lines.append(f"\nProbably sold, left out of the ranking ({len(ghosts)}):")
        lines += [f"  {c['price']:>8,} {c['dealer']} / {c['city']}, {c['state']}: {'; '.join(c['phantom_why'])}"
                  for c in ghosts]
    fails = payload["run"].get("failures") or {}
    lines += [f"WARNING: {n} failed: {e}" + (f" ({fails[n]} runs running)" if n in fails else "")
              for n, e in payload["run"]["errors"]]
    return "\n".join(lines)


def digest(payload):
    """One-line summary of what changed among clean focus-trim cars, or None when nothing did."""
    plat = focus_cars(payload, clean=True)
    new = [c for c in plat if c.get("status") == "NEW"]
    drops = [c for c in plat if (c.get("status") or "").startswith("DROP")]
    parts = []
    if new:
        best = min(new, key=lambda c: c["cost"])
        parts.append(f"{len(new)} new (best ${best['price']:,} {best['condition'].upper()}, "
                     f"{best['city'] or best['dealer']} {best['state']})")
    if drops:
        parts.append(f"{len(drops)} price drop{'s' if len(drops) > 1 else ''}")
    if payload["run"]["errors"]:
        fails = payload["run"].get("failures") or {}
        parts.append("failed: " + ", ".join(
            f"{n} ({fails[n]} runs running)" if n in fails else n for n, _ in payload["run"]["errors"]))
    return f"{payload['profile']['title']}: " + "; ".join(parts) if parts else None


def notify(message, html):
    import subprocess
    script = f'display notification {json.dumps(message)} with title "carfindatron" subtitle {json.dumps(str(html))}'
    subprocess.run(["osascript", "-e", script], check=False, timeout=20)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--zip", default=None, help="search origin; default from $CARFINDATRON_ZIP or ~/.config/carfindatron/config.json")
    p.add_argument("--save-zip", action="store_true", help="remember --zip in ~/.config/carfindatron/config.json")
    p.add_argument("--profiles", default=",".join(PROFILES), help=f"vehicles to scan: {', '.join(PROFILES)}")
    p.add_argument("--per-mile", type=float, default=None,
                   help="$ penalty per odometer mile (default: the market rate fitted from this scan's CPO prices)")
    d = analysis.Delivery()
    p.add_argument("--free-radius", type=float, default=d.free_radius, help="miles you would drive to; no cost inside it")
    p.add_argument("--ship-base", type=float, default=d.ship_base, help="$ flat part of an open-carrier quote")
    p.add_argument("--ship-per-mile", type=float, default=d.ship_per_mile, help="$ per mile of shipping distance")
    p.add_argument("--ship-min", type=float, default=d.ship_min, help="$ minimum shipping charge")
    p.add_argument("--inspection", type=float, default=d.inspection, help="$ pre-purchase inspection for a remote buy")
    p.add_argument("--typical-fee", type=int, default=analysis.TYPICAL_DOC_FEE,
                   help="$ doc fee assumed when no listing in the scan carries one at all")
    p.add_argument("--phantom-days", type=int, default=analysis.PHANTOM_MIN_DAYS,
                   help="days on the lot after which a listing with no photographs is treated as sold")
    p.add_argument("--sources", default=",".join(DAILY_SOURCES),
                   help=f"default {','.join(DAILY_SOURCES)}; {','.join(sorted(sources.BROWSER_SOURCES))} need a "
                        "browser session, so pass them with --augment. toyota_new drives an off-screen Chrome window")
    p.add_argument("--augment", action="store_true",
                   help="add the fetched sources to the last run instead of starting a new one")
    p.add_argument("--db", type=Path, default=HOME / "carfindatron.db")
    p.add_argument("--html", type=Path, default=HOME / "report.html",
                   help="landing page; each vehicle also gets report-<profile>.html beside it")
    p.add_argument("--report-only", action="store_true", help="rebuild the pages from the last run, no fetch")
    p.add_argument("--open", action="store_true", help="open the page in a browser")
    p.add_argument("--notify", action="store_true", help="macOS notification when focus-trim cars appear or drop in price")
    a = p.parse_args(argv)
    profiles = [PROFILES[k] for k in a.profiles.split(",")]
    if a.save_zip and a.zip:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps({"zip": a.zip}))
    a.zip = a.zip or configured_zip()
    if not a.zip and not a.report_only:
        print("no search ZIP: pass --zip NNNNN --save-zip once, or set CARFINDATRON_ZIP", file=sys.stderr)
        return 2

    a.db.parent.mkdir(parents=True, exist_ok=True)
    con = store.connect(a.db)
    names = a.sources.split(",")
    into = None
    if a.report_only or a.augment:
        last = con.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        if last is None:
            print("no runs stored yet", file=sys.stderr)
            return 1
        run_id = last
        into = last if a.augment else None
    if not a.report_only:
        wants_browser = bool(set(names) & sources.BROWSER_SOURCES)
        with (carfax_session() if wants_browser else contextlib.nullcontext()) as session:
            get_for = (lambda n: session.get if n in sources.BROWSER_SOURCES else None) if session else None
            run_id, errors = scan(con, a.zip, profiles, names, get_for=get_for, into=into)
        if run_id is None:
            print("every source failed: " + "; ".join(": ".join(e) for e in errors), file=sys.stderr)
            return 1
    delivery = analysis.Delivery(a.free_radius, a.ship_base, a.ship_per_mile, a.ship_min, a.inspection)
    a.html.parent.mkdir(parents=True, exist_ok=True)
    messages = []
    for i, prof in enumerate(profiles):
        payload = build(con, run_id, prof, a.per_mile, delivery, a.typical_fee, a.phantom_days)
        page = report.render(payload)
        (a.html.parent / f"report-{prof.key}.html").write_text(page)
        if i == 0:
            a.html.write_text(page)
        print(text(payload) + "\n")
        if a.notify and not a.report_only and (msg := digest(payload)):
            messages.append(msg)
    print(f"report: {a.html}")
    if messages:
        notify("; ".join(messages), a.html)
    if a.open:
        webbrowser.open(a.html.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
