"""
ci_refresh.py  –  GitHub-Actions version of refresh_dashboard.py

Reads Hazeltree files from  data/  (pushed there by Power Automate),
parses them with the same logic as the local script, injects the
snapshot into the dashboard HTML, and writes the result back.

Git commit/push is handled by the GitHub Actions workflow, not here.

To remove this automation:
  1. Delete this file and .github/workflows/refresh-dashboard.yml
  2. Remove the HTTP steps from your Power Automate flows
  Your local refresh_dashboard.py and bat file are unchanged.
"""

import csv, io, json, os, re, sys
from collections import Counter
from datetime import datetime
from bs4 import BeautifulSoup

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DASHBOARD  = os.path.join(SCRIPT_DIR, "GCM_LOC_Dashboard.html")
DATA_DIR   = os.path.join(SCRIPT_DIR, "data")

DATA_FILES = {
    "loan_board": os.path.join(DATA_DIR, "loan_board.csv"),
    "payments":   os.path.join(DATA_DIR, "upcoming_payments.txt"),
    "fees":       os.path.join(DATA_DIR, "upcoming_fees.txt"),
}

# Optional: cleanup provisions exported from Treasury Hub (Fabric prefs.series).
# If missing or unusable, the dashboard keeps whatever it shows today.
PREFS_FILE = os.path.join(DATA_DIR, "prefs_series.json")


# ── helpers (identical to refresh_dashboard.py) ──────────────────────

def load_loc_meta(html_text):
    match = re.search(r"const LOC_META = \{(.*?)\};", html_text, re.DOTALL)
    if not match:
        print("ERROR: Could not find LOC_META in dashboard HTML.")
        sys.exit(1)
    body = match.group(1).strip().rstrip(",")
    return json.loads("{" + body + "}")


def parse_money(s):
    if not s or s.strip() == "":
        return 0.0
    s = s.strip().replace('"', "").replace(",", "")
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_date(s):
    if not s or s.strip() == "":
        return None
    s = s.strip()
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def normalize_acct(raw, loc_meta):
    if not raw:
        return None
    raw = raw.strip()
    if raw in loc_meta:
        return raw
    with_acct = raw + "_ACCT"
    if with_acct in loc_meta:
        return with_acct
    lower_map = {k.lower(): k for k in loc_meta}
    if raw.lower() in lower_map:
        return lower_map[raw.lower()]
    if (raw + "_acct").lower() in lower_map:
        return lower_map[(raw + "_acct").lower()]
    return None


def parse_pct(s):
    if not s or s.strip() == "" or s.strip() == "0.00%":
        return None
    return s.strip()


# Hazeltree repeats the column headings as an ordinary table row; skip it.
HEADER_FIRST_CELLS = {"agreement", "agreement code"}


def is_header_row(first_cell):
    return (first_cell or "").replace(" ", " ").strip().lower() in HEADER_FIRST_CELLS


# ── parsers (identical to refresh_dashboard.py) ──────────────────────

def parse_loan_board(csv_text, loc_meta):
    reader = csv.DictReader(io.StringIO(csv_text))
    account_draws = {}
    for row in reader:
        acct = normalize_acct(row.get("Account", ""), loc_meta)
        if acct is None:
            continue
        meta = loc_meta[acct]
        if meta.get("vertical") != "PEREI":
            continue
        if meta.get("placeholder"):
            continue
        drawn = parse_money(row.get("Drawn Amount Base", "0"))
        draw = {
            "security_code": row.get("Security Code", "").strip(),
            "drawn": drawn,
            "open_date": parse_date(row.get("Open Date", "")),
            "maturity_date": parse_date(row.get("Maturity Date", "")),
            "days_to_maturity": parse_money(row.get("Days to Maturity", "")),
            "itd": int(parse_money(row.get("ITD Period", "0"))),
            "extensions": int(parse_money(row.get("Number of Extensions", "0"))),
            "rate": parse_pct(row.get("Rate", "")),
            "spread": parse_pct(row.get("Spread", "")),
            "benchmark": parse_pct(row.get("Benchmark", "")),
            "floor": parse_pct(row.get("Floor", "")),
            "next_reset": parse_date(row.get("NextResetDateInternal", "")),
            "daily_accrual": parse_money(row.get("Daily Accrual Local", "0")),
            "next_payment": parse_money(row.get("Next Interest Payment Local", "0")),
            "ptd": parse_money(row.get("PTD (Net)", "0")),
            "notes": row.get("Internal Notes", "").strip(),
        }
        if acct not in account_draws:
            account_draws[acct] = {
                "account": acct,
                "portfolio": row.get("Portfolio", "").strip(),
                "commitment": meta.get("commitment", 0),
                "draws": [],
            }
        account_draws[acct]["draws"].append(draw)

    facilities = []
    for acct, fac in account_draws.items():
        draws = fac["draws"]
        total_drawn = sum(d["drawn"] for d in draws)
        commitment = fac["commitment"]
        availability = commitment + total_drawn
        util_pct = round(abs(total_drawn) / commitment * 100, 1) if commitment else 0
        itds = [d["itd"] for d in draws if d["drawn"] != 0]
        oldest_itd = max(itds) if itds else 0
        resets = [d["next_reset"] for d in draws if d["next_reset"] and d["drawn"] != 0]
        earliest_reset = min(resets) if resets else None
        facilities.append({
            "account": acct,
            "portfolio": fac["portfolio"],
            "commitment": float(commitment),
            "total_drawn": round(total_drawn, 2),
            "availability": round(availability, 2),
            "utilization_pct": util_pct,
            "oldest_itd": oldest_itd,
            "earliest_reset": earliest_reset,
            "num_draws": len(draws),
            "draws": draws,
        })
    return facilities


def parse_payments(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    table = soup.find("table")
    if not table:
        return []
    rows = table.find_all("tr")
    payments = []
    for row in rows[1:]:
        cells = [c.get_text(separator=" ", strip=True) for c in row.find_all("td")]
        if len(cells) < 7:
            continue
        if cells[0] == "":
            cells = cells[1:]
        if is_header_row(cells[0]):
            continue
        amt_text = cells[5] if len(cells) > 5 else "0"
        drawn_text = cells[6] if len(cells) > 6 else "0"
        ccy = "USD"
        amt_clean = amt_text
        for c in ("USD", "GBP", "EUR", "CAD"):
            if c in amt_text:
                ccy = c
                amt_clean = amt_text.replace(c, "").strip()
                break
        drawn_clean = drawn_text
        for c in ("USD", "GBP", "EUR", "CAD"):
            drawn_clean = drawn_clean.replace(c, "").strip()
        payments.append({
            "agreement": cells[0].strip(),
            "lender": cells[1].strip(),
            "security_code": cells[2].strip(),
            "days_to_accrual": int(parse_money(cells[3])) if cells[3].strip() else 0,
            "reset_date": cells[4].strip(),
            "ccy": ccy,
            "payment_amount": parse_money(amt_clean),
            "drawn_amount": parse_money(drawn_clean),
        })
    return payments


def parse_fees(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    table = soup.find("table")
    if not table:
        return []
    rows = table.find_all("tr")
    fees = []
    for row in rows[1:]:
        cells = [c.get_text(separator=" ", strip=True) for c in row.find_all("td")]
        if len(cells) < 7:
            continue
        if cells[0] == "":
            cells = cells[1:]
        if is_header_row(cells[0]):
            continue
        fees.append({
            "agreement": cells[0].strip(),
            "days": int(parse_money(cells[1])) if cells[1].strip() else 0,
            "reset_date": cells[2].strip(),
            "amount": parse_money(cells[3]),
            "unused_amount": parse_money(cells[4]),
            "fee_type": cells[5].strip(),
            "rate_type": cells[6].strip(),
            "rate": cells[7].strip() if len(cells) > 7 else "",
        })
    return fees


# ── unmapped-name report (log only; never changes the output) ────────

def load_pay_map(html_text):
    match = re.search(r"const PAY_MAP = \{(.*?)\};", html_text, re.DOTALL)
    body = match.group(1).strip().rstrip(",")
    return json.loads("{" + body + "}")


def load_fee_agreements(html_text):
    match = re.search(r"const PEREI_FEE_AGREEMENTS = new Set\(\[(.*?)\]\);", html_text, re.DOTALL)
    body = match.group(1).strip().rstrip(",")
    return json.loads("[" + body + "]")


def _nbsp(s):
    return (s or "").replace(" ", " ")


def report_unmapped(loan_csv, payments, fees, loc_meta, html_text):
    """Print every loan-board account, payment agreement and fee agreement
    the dashboard config doesn't recognise, so Hazeltree renames show up in
    the Actions log the same day. Matching mirrors the dashboard exactly."""
    try:
        rows = csv.DictReader(io.StringIO(loan_csv))
        accts = Counter(
            (r.get("Account") or "").strip() for r in rows
            if normalize_acct(r.get("Account", ""), loc_meta) is None
        )
        pay_map = load_pay_map(html_text)
        pay_unmapped = Counter(
            _nbsp(p["agreement"]) for p in payments if _nbsp(p["agreement"]) not in pay_map
        )
        fee_names = {x.lower() for x in load_fee_agreements(html_text)}
        fee_unmapped = Counter(
            _nbsp(f["agreement"]) for f in fees if _nbsp(f["agreement"]).lower() not in fee_names
        )
        sections = [
            ("Loan board accounts not in LOC_META", accts),
            ("Payment agreements not in PAY_MAP", pay_unmapped),
            ("Fee agreements not in PEREI_FEE_AGREEMENTS", fee_unmapped),
        ]
        print("      Unmapped names (not shown on dashboard; expected for non-PEREI,")
        print("      but a PEREI name here usually means Hazeltree renamed it):")
        for title, counts in sections:
            print(f"        {title}: {len(counts)}")
            for name, n in sorted(counts.items(), key=lambda kv: kv[0].lower()):
                print(f"          - {name!r} ({n} row{'s' if n != 1 else ''})")
    except Exception as e:  # reporting must never block a refresh
        print(f"      WARNING: could not build unmapped-name report ({e}); continuing.")


# ── publish guard: refuse to overwrite a good snapshot with a bad one ─

# Fail if today's facility count falls below this share of the count
# already on the live dashboard (e.g. 40 live -> fail at 19 or fewer).
MIN_FACILITY_RATIO = 0.5


def snapshot_facility_count(html_text):
    """Facilities in the snapshot currently embedded in the HTML, or None."""
    match = re.search(r"const facilities = (\[.*?\]);", html_text, re.DOTALL)
    if not match:
        return None
    try:
        return len(json.loads(match.group(1)))
    except ValueError:
        return None


def refresh_problem(new_count, previous_count):
    """Return a reason string if this refresh must not be published, else None."""
    if new_count == 0:
        return "parsed 0 facilities (empty, truncated or malformed loan board?)"
    if previous_count and new_count < previous_count * MIN_FACILITY_RATIO:
        return (f"facility count fell from {previous_count} to {new_count}, "
                f"more than {int((1 - MIN_FACILITY_RATIO) * 100)}% (bad or partial loan board?)")
    return None


# ── cleanup provisions from Treasury Hub (optional; never blocks) ─────
#
# data/prefs_series.json holds rows from Fabric prefs.series. Values are
# calendar days; 0 means "no provision". Each dashboard facility points at a
# portfolio via LOC_META "pref_portfolio_id". The result goes into the
# machine-written `const prefs = {...};` line inside loadSnapshot(); LOC_META
# is never rewritten. If anything is wrong with the file, that line is left
# exactly as it is, so the page keeps showing what it shows today.

MIN_PREF_PORTFOLIOS = 30
PREFS_SLOT = re.compile(r"const prefs = \{.*?\};", re.DOTALL)


def _pref_rows(data):
    """Accept a plain list, {"rows": [...]}, or Power Automate's SQL shape
    {"ResultSets": {"Table1": [...]}}. Returns a list or None."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("rows"), list):
            return data["rows"]
        rs = data.get("ResultSets")
        if isinstance(rs, dict) and isinstance(rs.get("Table1"), list):
            return rs["Table1"]
    return None


def _whole_days(v):
    """Non-negative whole number of days, or None if the value is unusable."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v >= 0 else None
    if isinstance(v, float) and v.is_integer():
        return int(v) if v >= 0 else None
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def load_prefs(path):
    """Return ({portfolio_id: {"req": int, "tgt": int}}, None) when the file is
    usable, or (None, reason) when it isn't."""
    if not os.path.exists(path):
        return None, "no prefs_series.json"
    with open(path, "r", encoding="utf-8-sig") as f:
        text = f.read()
    if not text.strip():
        return None, "prefs_series.json is empty"
    try:
        data = json.loads(text)
    except ValueError as e:
        return None, f"prefs_series.json is not valid JSON ({e})"
    rows = _pref_rows(data)
    if rows is None:
        return None, "prefs_series.json has an unrecognised layout"

    by_pid, notice_by_pid, skipped = {}, {}, 0
    for r in rows:
        if not isinstance(r, dict):
            skipped += 1
            continue
        pid = _whole_days(r.get("PortfolioId"))
        req = _whole_days(r.get("requiredCleanupProvision"))
        tgt = _whole_days(r.get("internalTargetCleanupProvision"))
        if pid is None or req is None or tgt is None:
            skipped += 1
            continue
        by_pid.setdefault(pid, set()).add((req, tgt))
        notice = _notice_terms(r)
        if notice:
            notice_by_pid.setdefault(pid, set()).add(notice)
    if skipped:
        print(f"      Prefs: skipped {skipped} row(s) with missing or invalid values.")
    if len(by_pid) < MIN_PREF_PORTFOLIOS:
        return None, (f"prefs_series.json has only {len(by_pid)} usable portfolio(s) "
                      f"(need at least {MIN_PREF_PORTFOLIOS})")

    prefs = {}
    for pid, values in by_pid.items():
        req = max(v[0] for v in values)
        tgt = max(v[1] for v in values)
        if len(values) > 1:
            print(f"      WARNING: Prefs portfolio {pid}: series disagree {sorted(values)}; "
                  f"using the largest (required {req}, internal {tgt}).")
        prefs[pid] = {"req": req, "tgt": tgt}
        terms = notice_by_pid.get(pid)
        if terms:
            # Longest notice wins (earliest date), so a disagreement can only make us early.
            stated = max(t[0] for t in terms)
            minimum = max(t[1] for t in terms)
            business = any(t[2] for t in terms)
            cal = sorted(t[3] for t in terms)[0]
            if len(terms) > 1:
                print(f"      WARNING: Prefs portfolio {pid}: series disagree on capital call notice "
                      f"{sorted(terms)}; using stated {stated}, minimum {minimum}.")
            prefs[pid].update({"ns": stated, "nm": minimum, "bd": 1 if business else 0, "cal": cal})
    return prefs, None


# Capital call notice terms (optional columns). Returns
# (stated, minimum, is_business_days, calendar) or None if not usable.
def _notice_terms(r):
    stated = _whole_days(r.get("capitalCallStatedNoticePeriod"))
    minimum = _whole_days(r.get("capitalCallMinimumNoticePeriod"))
    day_type = str(r.get("capitalCallDayType") or "").strip().lower()
    cal = str(r.get("capitalCallInvestorCalendarJurisdiction") or "").strip().upper()
    if not stated or day_type not in ("business", "calendar"):
        return None
    if not minimum or minimum > stated:
        minimum = stated
    if day_type == "business" and cal not in HOLIDAY_CALENDARS:
        return None  # no holiday calendar for it, so we can't count business days
    return (stated, minimum, day_type == "business", cal)


# ── holiday calendars for counting business days (optional; never blocks) ──
#
# Investor calendar jurisdiction (Treasury Hub) -> country for the `holidays`
# package. The result goes into the machine-written `const bizHolidays = {...};`
# line inside loadSnapshot(). Weekends are always non-business days.
HOLIDAY_CALENDARS = {"USA": ("US", None), "GBR": ("GB", "ENG"), "LUX": ("LU", None),
                     "KOR": ("KR", None), "CHN": ("CN", None)}
HOLIDAYS_SLOT = re.compile(r"const bizHolidays = \{.*?\};", re.DOTALL)


def holiday_lists(calendars, year):
    """{calendar: [ISO dates]} for last year through two years ahead, or None."""
    try:
        import holidays
    except ImportError:
        return None
    years = list(range(year - 1, year + 3))
    out = {}
    for cal in sorted(calendars):
        country, subdiv = HOLIDAY_CALENDARS[cal]
        kw = {"subdiv": subdiv} if subdiv else {}
        days = holidays.country_holidays(country, years=years, **kw)
        out[cal] = sorted(d.isoformat() for d in days if d.weekday() < 5)
    return out


def apply_holidays(html_text, used_prefs, year):
    """Return the HTML with the holiday line refreshed, or unchanged on any problem."""
    try:
        if not HOLIDAYS_SLOT.search(html_text):
            return html_text
        cals = {p["cal"] for p in used_prefs.values() if p.get("bd") and p.get("cal")}
        if not cals:
            return html_text
        lists = holiday_lists(cals, year)
        if lists is None:
            print("      Holiday calendars: `holidays` package not installed; leaving them as they are.")
            return html_text
        print(f"      Holiday calendars: {', '.join(sorted(lists))} ({year - 1}-{year + 2}).")
        text = json.dumps(lists, separators=(",", ":"))
        return HOLIDAYS_SLOT.sub(lambda m: "const bizHolidays = " + text + ";", html_text, count=1)
    except Exception as e:  # never block a refresh
        print(f"      WARNING: could not apply holiday calendars ({e}); leaving them as they are.")
        return html_text


def apply_prefs(html_text, loc_meta, prefs_path=PREFS_FILE):
    """Return the HTML with the prefs line refreshed, or unchanged on any problem."""
    try:
        prefs, reason = load_prefs(prefs_path)
        if prefs is None:
            print(f"      Cleanup provisions: {reason}; leaving them as they are.")
            return html_text
        if not PREFS_SLOT.search(html_text):
            print("      Cleanup provisions: page has no prefs slot; leaving them as they are.")
            return html_text

        wanted = {}
        for acct, meta in loc_meta.items():
            pid = meta.get("pref_portfolio_id")
            if pid is not None:
                wanted.setdefault(pid, []).append(meta.get("display", acct))
        if not wanted:
            print("      Cleanup provisions: no facility has a pref_portfolio_id; leaving them as they are.")
            return html_text

        # Publish only the portfolios the dashboard actually uses.
        used = {str(pid): prefs[pid] for pid in sorted(wanted) if pid in prefs}
        missing = sorted(pid for pid in wanted if pid not in prefs)
        for pid in missing:
            print(f"      WARNING: Prefs has no portfolio {pid} ({', '.join(wanted[pid])}); "
                  f"that facility keeps its LOC_META values.")
        print(f"      Cleanup provisions: {len(used)} portfolio(s) from Treasury Hub "
              f"({len(prefs)} in file).")
        with_notice = sum(1 for p in used.values() if "ns" in p)
        if with_notice:
            print(f"      Capital call notice terms: {with_notice} portfolio(s).")
        prefs_json = json.dumps(used, separators=(",", ":"))
        html_text = PREFS_SLOT.sub(lambda m: "const prefs = " + prefs_json + ";", html_text, count=1)
        return apply_holidays(html_text, used, (chicago_now() or datetime.now()).year)
    except Exception as e:  # provisions must never block a refresh
        print(f"      WARNING: could not apply cleanup provisions ({e}); leaving them as they are.")
        return html_text


# ── snapshot injection (identical to refresh_dashboard.py) ───────────

def chicago_now():
    """Current Chicago (CT) time, or None if the time zone database isn't available."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Chicago"))
    except Exception:
        return None


def refreshed_time_label():
    """' · Updated 1:33 PM CT' (Chicago time of this refresh), or '' if the
    time zone database isn't available, so the header just shows the date."""
    now = chicago_now()
    if now is None:
        return ""
    hour = now.hour % 12 or 12
    return f" · Updated {hour}:{now.minute:02d} {'AM' if now.hour < 12 else 'PM'} CT"


def embedded_snapshot(html_text):
    """(facilities, payments, fees) currently embedded in the HTML, or None."""
    found = []
    for name in ("facilities", "payments", "fees"):
        match = re.search(r"const " + name + r" = (\[.*?\]);", html_text, re.DOTALL)
        if not match:
            return None
        try:
            found.append(json.loads(match.group(1)))
        except ValueError:
            return None
    return tuple(found)


def inject_snapshot(html_text, facilities, payments, fees, data_date):
    fac_json = json.dumps(facilities, ensure_ascii=False)
    pay_json = json.dumps(payments, ensure_ascii=False)
    fee_json = json.dumps(fees, ensure_ascii=False)

    date_obj = datetime.strptime(data_date, "%Y-%m-%d")
    short_date = date_obj.strftime("%b ") + str(date_obj.day)
    long_date  = date_obj.strftime("%B ") + str(date_obj.day) + ", " + str(date_obj.year)

    html_text = re.sub(
        r"const facilities = \[.*?\];",
        lambda m: "const facilities = " + fac_json + ";",
        html_text, count=1, flags=re.DOTALL,
    )
    html_text = re.sub(
        r"const payments = \[.*?\];",
        lambda m: "const payments = " + pay_json + ";",
        html_text, count=1, flags=re.DOTALL,
    )
    html_text = re.sub(
        r"const fees = \[.*?\];",
        lambda m: "const fees = " + fee_json + ";",
        html_text, count=1, flags=re.DOTALL,
    )
    html_text = re.sub(
        r"state\.dataDate = '[^']*';",
        "state.dataDate = '" + data_date + "';",
        html_text,
    )
    html_text = re.sub(
        r"'Snapshot . [^']*'",
        "'Snapshot \u00b7 " + short_date + "'",
        html_text,
    )
    html_text = re.sub(
        r"'Data as of [^']*'",
        "'Data as of " + long_date + refreshed_time_label() + "'",
        html_text,
    )
    html_text = re.sub(
        r"// Embedded snapshot from Loan Board LD \S+",
        "// Embedded snapshot from Loan Board LD " + data_date,
        html_text,
    )
    return html_text


# ── main ─────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("  PEREI LOC Dashboard - CI Refresh (GitHub Actions)")
    print("=" * 60)
    print()

    # 1. Verify data files exist
    print("[1/4] Checking data files...")
    for name, path in DATA_FILES.items():
        if not os.path.exists(path):
            print(f"ERROR: Missing {name} at {path}")
            sys.exit(1)
        size = os.path.getsize(path)
        print(f"      {os.path.basename(path)}: {size} bytes")

    # 2. Read files
    print("[2/4] Reading files...")
    with open(DATA_FILES["loan_board"], "r", encoding="utf-8") as f:
        loan_csv = f.read()
    with open(DATA_FILES["payments"], "r", encoding="utf-8") as f:
        payments_html = f.read()
    with open(DATA_FILES["fees"], "r", encoding="utf-8") as f:
        fees_html = f.read()

    if not os.path.exists(DASHBOARD):
        print(f"ERROR: Dashboard not found at {DASHBOARD}")
        sys.exit(1)
    with open(DASHBOARD, "r", encoding="utf-8") as f:
        html = f.read()

    # 3. Parse
    print("[3/4] Parsing data...")
    loc_meta = load_loc_meta(html)
    facilities = parse_loan_board(loan_csv, loc_meta)
    payments = parse_payments(payments_html)
    fees = parse_fees(fees_html)

    active = [f for f in facilities if f["total_drawn"] != 0]
    print(f"      {len(facilities)} facilities ({len(active)} with active draws)")
    print(f"      {len(payments)} upcoming payments")
    print(f"      {len(fees)} upcoming fees")
    report_unmapped(loan_csv, payments, fees, loc_meta, html)

    # Guard: never replace the live snapshot with an empty or gutted one.
    previous = snapshot_facility_count(html)
    if previous is None:
        print("      WARNING: could not read current snapshot; only the zero-facility check applies.")
    else:
        print(f"      Live dashboard currently has {previous} facilities.")
    problem = refresh_problem(len(facilities), previous)
    if problem:
        print()
        print(f"ERROR: Refusing to publish this refresh: {problem}.")
        print("       The dashboard HTML was NOT changed; the live page keeps the last good data.")
        print("       Check the data/ files, then re-run the workflow.")
        sys.exit(1)

    # 4. Inject and write
    if embedded_snapshot(html) == (facilities, payments, fees):
        # No new Hazeltree data (e.g. the evening safety-net run): keep the
        # date and time of the refresh that actually brought this data.
        print("[4/4] Hazeltree data unchanged; keeping the current date and time.")
    else:
        # Dates are Chicago dates, so an evening or weekend run isn't
        # labelled with tomorrow's (UTC) date.
        data_date = (chicago_now() or datetime.now()).strftime("%Y-%m-%d")
        print(f"[4/4] Injecting snapshot (date: {data_date})...")
        html = inject_snapshot(html, facilities, payments, fees, data_date)
    html = apply_prefs(html, loc_meta)
    with open(DASHBOARD, "w", encoding="utf-8") as f:
        f.write(html)
    print("      Dashboard HTML updated.")

    print()
    print("=" * 60)
    print("  SUCCESS - Dashboard updated. Workflow will commit & push.")
    print("=" * 60)


if __name__ == "__main__":
    main()
