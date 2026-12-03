"""
Payroll from attendance (SMALL-BUSINESS.md).

Reads attendance in the three shapes small offices have:
  - a biometric machine export (ZKTeco and similar): one row per punch, with a person (AC-No / ID / Name) and a
    date-time (or Date and Time columns); first punch = in, last punch = out
  - a monthly grid: one row per person, a column per day (1..31) holding P / A / L / H / HD / OFF or "09:05-18:10"
  - a summary sheet: one row per person with Present / Absent / Leave / Late / Overtime columns

and the staff list (DATA_DIR/smallbiz/staff.json: salary, allowance, IBAN, advances) and the office's rules
(DATA_DIR/smallbiz/payroll_rules.json: timings, grace minutes, how many lates make a day, day divisor, weekly off,
holidays, paid leaves, overtime rate, income tax on/off with an editable slab table).

run() computes everything in code and writes: a salary sheet workbook (Salary sheet, Daily attendance, Bank transfer,
Check these), one PDF with every payslip, and a bank transfer CSV. close() then takes this month's advance
installments off the staff list (only when the user says the payroll is final). Nothing pays anyone.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import re
import time
import uuid
from decimal import ROUND_HALF_UP, Decimal

from . import data_dir

DEFAULT_RULES: dict = {
    "start": "09:00",               # office timing
    "end": "18:00",
    "grace_min": 15,                # in after start+grace = late
    "lates_per_day": 3,             # this many lates = one day's pay cut (0 = lates aren't cut)
    "divisor": "30",                # one day's pay = salary / 30 | 26 | "month" (days in the month)
    "weekly_off": ["Sun"],
    "holidays": [],                 # ["2026-12-25", ...]
    "paid_leaves_per_month": 0,     # leaves (L) beyond this are unpaid
    "half_day_hours": 4,            # worked less than this = half day
    "overtime": True,
    "overtime_after_min": 30,       # minutes past closing before overtime counts; counted in 30-minute steps
    "overtime_multiplier": 1.0,     # 2.0 = double rate (factories under the Factories Act)
    "tax": "off",                   # "slabs" = deduct salaried income tax from the table below
    "tax_year": "FY2025-26 (check FBR's salaried slabs each July)",
    "tax_slabs": [                  # [annual income from, fixed tax, % on the amount above 'from']
        [0, 0, 0], [600000, 0, 1], [1200000, 6000, 11], [2200000, 116000, 23],
        [3200000, 346000, 30], [4100000, 616000, 35],
    ],
    "tax_surcharge_above": 10000000,
    "tax_surcharge_pct": 9,
    "eobi_employee": 0,             # fixed monthly employee share, e.g. 370 (1% of minimum wage)
}
_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def _json(name: str, default):
    try:
        v = json.loads((data_dir() / name).read_text(encoding="utf-8"))
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def _save(name: str, value) -> None:
    p = data_dir() / name
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# ------------------------------------------------------------------ rules and staff

def rules() -> dict:
    r = dict(DEFAULT_RULES)
    r.update(_json("payroll_rules.json", {}))
    return r


def set_rules(changes: dict) -> dict:
    cur = _json("payroll_rules.json", {})
    for k, v in (changes or {}).items():
        if k not in DEFAULT_RULES:
            raise ValueError(f"Unknown payroll rule '{k}'. Known: {', '.join(DEFAULT_RULES)}")
        cur[k] = v
    _save("payroll_rules.json", cur)
    return rules()


STAFF_FIELDS = ("name", "code", "salary", "allowance", "bank", "iban", "cnic", "designation", "advance", "installment",
                "overtime", "tax", "phone")


def staff() -> list[dict]:
    return _json("staff.json", [])


def find(people: list[dict], who: str = "", code: str = "") -> dict | None:
    code, k = str(code or "").strip(), _key(who)
    if code:
        hit = next((p for p in people if str(p.get("code", "")).strip() == code), None)
        if hit:
            return hit
    if not k:
        return None
    return (next((p for p in people if _key(p.get("name")) == k), None)
            or next((p for p in people if k and (k in _key(p.get("name")) or _key(p.get("name")) in k)), None))


def upsert(person: dict) -> dict:
    people = staff()
    name = str(person.get("name", "")).strip()
    cur = find(people, name, person.get("code", ""))
    if cur is None:
        if not name:
            raise ValueError("A new staff member needs a name.")
        cur = {"name": name}
        people.append(cur)
    for k, v in person.items():
        if k in STAFF_FIELDS and v not in (None, ""):
            cur[k] = v
    for k in ("salary", "allowance", "advance", "installment"):
        if k in cur:
            cur[k] = str(_d(re.sub(r"[^\d.\-]", "", str(cur[k])) or 0))
    _save("staff.json", people)
    return cur


def remove(who: str) -> bool:
    people = staff()
    hit = find(people, who)
    if not hit:
        return False
    _save("staff.json", [p for p in people if p is not hit])
    return True


def import_staff(source: str) -> list[dict]:
    """Staff from a sheet with Name and Salary columns (plus any of code, IBAN, bank, CNIC, allowance...)."""
    from .. import dataentry
    from ..platform_utils import resolve_path

    t = dataentry.load(source, resolve=resolve_path)
    names = {
        "name": r"^(employee|staff|worker)?\s*name", "code": r"\b(code|emp(loyee)? ?(id|no)|ac-?no|id)\b",
        "salary": r"salary|basic|pay\b|wage", "allowance": r"allowance", "bank": r"^bank( name)?$",
        "iban": r"iban|account|a/c", "cnic": r"cnic|nic\b", "designation": r"designation|post|role|job",
        "phone": r"phone|mobile|whats", "advance": r"advance|loan", "installment": r"install|deduct per month",
    }
    col = {}
    for k, pat in names.items():
        col[k] = next((h for h in t.headers if re.search(pat, h, re.I) and h not in col.values()), None)
    if not col["name"] or not col["salary"]:
        raise ValueError("The staff sheet needs a Name column and a Salary column.")
    out = []
    for r in t.records():
        if not str(r.get(col["name"], "")).strip():
            continue
        out.append(upsert({k: r.get(h, "") for k, h in col.items() if h}))
    return out


# ------------------------------------------------------------------ reading attendance

def _time(v: str) -> dt.time | None:
    s = str(v or "").strip().lower().replace(".", ":")
    m = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?\s*(am|pm)?$", s)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if m.group(3) == "pm" and h < 12:
        h += 12
    if m.group(3) == "am" and h == 12:
        h = 0
    return dt.time(h, mi) if h < 24 and mi < 60 else None


def _datetime(v: str) -> dt.datetime | None:
    from ..dataentry import parse_date

    s = str(v or "").strip()
    m = re.match(r"^(\S+)\s+(\d{1,2}[:.]\d{2}(?::\d{2})?\s*(?:[ap]m)?)$", s, re.I)
    if not m:
        m2 = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", s)
        if m2:
            return dt.datetime.fromisoformat(m2.group(1) + " " + m2.group(2))
        return None
    day, t = parse_date(m.group(1)), _time(m.group(2))
    return dt.datetime.combine(day, t) if day and t else None


def _grid_days(headers: list[str]) -> dict[int, int]:
    """Column index -> day of month, for a monthly grid's '1'..'31' (or '01-Nov', '2026-11-01') headers."""
    from ..dataentry import parse_date

    out = {}
    for i, h in enumerate(headers):
        s = str(h).strip()
        if re.fullmatch(r"\d{1,2}(\.0)?", s) and 1 <= int(float(s)) <= 31:
            out[i] = int(float(s))
        else:
            d = parse_date(s) if re.search(r"\d", s) else None
            if d:
                out[i] = d.day
    return out


def read_attendance(source: str) -> dict:
    """{"kind": punches|grid|summary, "people": {display name: {...}}, "month": (y, m) | None, "origin"}"""
    from .. import dataentry
    from ..platform_utils import resolve_path

    t = dataentry.load(source, resolve=resolve_path)
    if not t.headers:
        raise ValueError("I couldn't read an attendance table from that.")
    hs = t.headers
    find_h = lambda pat: next((h for h in hs if re.search(pat, h, re.I)), None)  # noqa: E731
    name_h = find_h(r"^(employee|emp|staff|user)?\s*name")
    code_h = find_h(r"\b(ac-?no|emp(loyee)? ?(id|no|code)|user ?id|code|badge|enroll|^no\.?$|^id$)")
    who = lambda r: (str(r.get(name_h, "")).strip() if name_h else "") or (str(r.get(code_h, "")).strip() if code_h else "")  # noqa: E731
    days = _grid_days(hs)
    if len(days) >= 20:
        people = {}
        for row in t.rows:
            r = dict(zip(hs, row))
            w = who(r)
            if not w:
                continue
            marks = {days[i]: str(row[i]).strip() for i in days if i < len(row)}
            people[w] = {"code": str(r.get(code_h, "")).strip() if code_h else "", "marks": marks}
        return {"kind": "grid", "people": people, "month": None, "origin": t.origin}
    dt_h = find_h(r"date ?/ ?time|datetime|check ?time|punch ?time|log ?time|^time$|timestamp")
    date_h = find_h(r"^date$|^(att|attendance|log|punch)? ?date$")
    time_h = find_h(r"^(time|punch|check)( ?in)?$|^time$") if dt_h is None or dt_h == date_h else None
    in_h, out_h = find_h(r"^(time|check|clock)? ?in$|in ?time|arrival"), find_h(r"^(time|check|clock)? ?out$|out ?time|departure|leave time")
    if (dt_h or (date_h and (time_h or in_h))) and (name_h or code_h):
        people: dict = {}
        months: dict[tuple, int] = {}
        for r in t.records():
            w = who(r)
            if not w:
                continue
            stamps = []
            if dt_h and dt_h != date_h:
                x = _datetime(r.get(dt_h, ""))
                stamps = [x] if x else []
            else:
                from ..dataentry import parse_date

                day = parse_date(str(r.get(date_h, "")).split(" ")[0])
                if day:
                    for h in [h for h in (time_h, in_h, out_h) if h]:
                        tm = _time(r.get(h, ""))
                        if tm:
                            stamps.append(dt.datetime.combine(day, tm))
            p = people.setdefault(w, {"code": str(r.get(code_h, "")).strip() if code_h else "", "punches": {}})
            for x in stamps:
                p["punches"].setdefault(x.date().isoformat(), []).append(x.strftime("%H:%M"))
                months[(x.year, x.month)] = months.get((x.year, x.month), 0) + 1
        if not months:
            raise ValueError("I found the people but no readable dates and times in the attendance.")
        return {"kind": "punches", "people": people, "month": max(months, key=months.get), "origin": t.origin}
    cols = {k: find_h(p) for k, p in (("present", r"present|days worked|attend"), ("absent", r"absent"),
                                      ("leave", r"leave"), ("late", r"late"), ("ot", r"overtime|\bot\b"),
                                      ("half", r"half"))}
    if (name_h or code_h) and (cols["present"] or cols["absent"]):
        people = {}
        for r in t.records():
            w = who(r)
            if w:
                num = lambda k: float(re.sub(r"[^\d.]", "", str(r.get(cols[k], "") or "")) or 0) if cols[k] else 0.0  # noqa: E731
                people[w] = {"code": str(r.get(code_h, "")).strip() if code_h else "",
                             "summary": {k: num(k) for k in cols}, "has": {k: bool(cols[k]) for k in cols}}
        return {"kind": "summary", "people": people, "month": None, "origin": t.origin}
    raise ValueError("I couldn't tell how this attendance is laid out. It needs a Name (or ID) column plus either "
                     "punch dates/times, day columns 1-31, or Present/Absent columns.")


# ------------------------------------------------------------------ computing one month

def _month(month: str, guess: tuple | None) -> tuple[int, int]:
    s = (month or "").strip().lower()
    today = dt.date.today()
    if s:
        m = re.match(r"^(\d{4})-(\d{1,2})$", s)
        if m:
            return int(m.group(1)), int(m.group(2))
        for i, nm in enumerate(calendar.month_name):
            if i and (s.startswith(nm.lower()[:3])):
                y = re.search(r"\d{4}", s)
                yr = int(y.group(0)) if y else (today.year if i <= today.month else today.year - 1)
                return yr, i
        if s in ("last", "last month", "previous"):
            first = today.replace(day=1) - dt.timedelta(days=1)
            return first.year, first.month
    if guess:
        return guess
    first = today.replace(day=1) - dt.timedelta(days=1)
    return first.year, first.month


def _mins(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def annual_tax(income: Decimal, r: dict) -> Decimal:
    slabs = sorted(r.get("tax_slabs") or [], key=lambda s: s[0])
    tax = Decimal(0)
    for frm, fixed, pct in slabs:
        if income > Decimal(str(frm)):
            tax = Decimal(str(fixed)) + (income - Decimal(str(frm))) * Decimal(str(pct)) / 100
    if income > Decimal(str(r.get("tax_surcharge_above") or 10 ** 12)):
        tax += tax * Decimal(str(r.get("tax_surcharge_pct") or 0)) / 100
    return _d(tax)


def _per_day(salary: Decimal, r: dict, ndays: int) -> Decimal:
    div = str(r.get("divisor", "30")).strip().lower()
    n = ndays if div.startswith("m") else int(float(div or 30))
    return salary / Decimal(n)


def _person_month(info: dict, kind: str, y: int, m: int, r: dict, span: tuple | None = None) -> dict:
    ndays = calendar.monthrange(y, m)[1]
    offs = {_DAYS.index(d[:3].title()) for d in r.get("weekly_off") or [] if d[:3].title() in _DAYS}
    hol = set(r.get("holidays") or [])
    start, end = _mins(_time(r["start"]) or dt.time(9)), _mins(_time(r["end"]) or dt.time(18))
    res = {"working": 0, "present": 0.0, "absent": 0.0, "leave": 0.0, "late": 0, "half": 0, "ot_min": 0,
           "missing_punch": [], "daily": []}
    if kind == "summary":
        s, has = info["summary"], info["has"]
        work = sum(1 for d in range(1, ndays + 1)
                   if dt.date(y, m, d).weekday() not in offs and dt.date(y, m, d).isoformat() not in hol)
        res["working"] = work
        res["present"] = s["present"] if has["present"] else max(0.0, work - s["absent"] - s["leave"])
        res["absent"] = s["absent"] if has["absent"] else max(0.0, work - s["present"] - s["leave"])
        res["leave"], res["late"], res["half"] = s["leave"], int(s["late"]), int(s["half"])
        res["ot_min"] = int(round(s["ot"] * 60))
        return res
    for d in range(1, ndays + 1):
        day = dt.date(y, m, d)
        iso = day.isoformat()
        if span and not (span[0] <= iso <= span[1]):
            continue  # the export doesn't cover this day: neither present nor absent
        off = day.weekday() in offs or iso in hol
        if not off:
            res["working"] += 1
        status, tin, tout, late_m, ot_m, hours = "", "", "", 0, 0, 0.0
        if kind == "grid":
            mark = str(info["marks"].get(d, "")).strip()
            low = mark.lower()
            rng = re.match(r"^(\d{1,2}[:.]\d{2}\s*(?:[ap]m)?)\s*[-–to ]+\s*(\d{1,2}[:.]\d{2}\s*(?:[ap]m)?)$", low)
            if rng:
                tin, tout = rng.group(1), rng.group(2)
                status = "P"
            elif low in ("p", "present", "✓", "x", "1", "w", "wfh"):
                status = "P"
            elif low in ("late", "lt", "p(l)", "p/l", "lp", "p-late", "p late", "p(late)"):
                status = "P"
                late_m = int(r.get("grace_min", 15)) + 1
            elif low in ("a", "absent", "0", "ab"):
                status = "A"
            elif low in ("l", "leave", "cl", "sl", "al", "el", "pl"):
                status = "L"
            elif low in ("hd", "h/d", "half", "half day", "½", "0.5"):
                status = "HD"
            elif low in ("h", "holiday", "off", "wo", "w/o", "rest", "ph", "gh", "-", "") or off:
                status = "OFF" if (off or low) else ""
            else:
                status = "?"
            if tin:
                a, b = _time(tin), _time(tout)
                if a and b:
                    hours = max(0.0, (_mins(b) - _mins(a)) / 60)
                    late_m = max(0, _mins(a) - start)
                    ot_m = max(0, _mins(b) - end) if not off else int(hours * 60)
        else:
            ps = sorted(set(info["punches"].get(iso, [])))
            if ps:
                status = "P"
                tin = ps[0]
                a = _time(tin)
                late_m = max(0, _mins(a) - start) if a else 0
                if len(ps) >= 2:
                    tout = ps[-1]
                    b = _time(tout)
                    hours = max(0.0, (_mins(b) - _mins(a)) / 60)
                    ot_m = max(0, _mins(b) - end) if not off else int(hours * 60)
                else:
                    res["missing_punch"].append(iso)
        if status == "P" and hours and hours < float(r.get("half_day_hours") or 0) and not off:
            status = "HD"
        if off and status not in ("P", "HD"):
            res["daily"].append([iso, _DAYS[day.weekday()], "", "", "", "OFF", 0, 0])
            continue
        if off and status in ("P", "HD"):
            status = "P (off day)"
        if not status:
            status = "A" if not off else "OFF"
        if status == "A":
            res["absent"] += 1
        elif status == "L":
            res["leave"] += 1
        elif status == "HD":
            res["half"] += 1
            res["present"] += 0.5
        elif status.startswith("P") and not off:
            res["present"] += 1
        if status.startswith("P") and not off and late_m > int(r.get("grace_min", 15)):
            res["late"] += 1
        else:
            late_m = 0 if not status.startswith("P") else late_m
        if r.get("overtime") and ot_m >= int(r.get("overtime_after_min", 30)):
            ot_m = (ot_m // 30) * 30
            res["ot_min"] += ot_m
        else:
            ot_m = 0
        res["daily"].append([iso, _DAYS[day.weekday()], tin, tout, round(hours, 2), status, late_m, ot_m])
    return res


def run(source: str, month: str = "", out: str = "", slips: bool = True) -> dict:
    att = read_attendance(source)
    y, m = _month(month, att["month"])
    r = rules()
    people = staff()
    label = f"{calendar.month_name[m]} {y}"
    ndays = calendar.monthrange(y, m)[1]
    rows, daily, transfers, problems, slips_data = [], [], [], [], []
    seen_ids: set[int] = set()
    span = None
    if att["kind"] == "punches":
        days_seen = sorted(d for info in att["people"].values() for d in info["punches"] if d.startswith(f"{y}-{m:02d}"))
        if days_seen:
            span = (days_seen[0], days_seen[-1])
            first, last = f"{y}-{m:02d}-01", f"{y}-{m:02d}-{ndays:02d}"
            if span[0] > first or span[1] < last:
                problems.append(f"The attendance only covers {span[0]} to {span[1]}; days outside that aren't counted as "
                                "absent. If staff were off on those days, that's fine.")
    for disp, info in att["people"].items():
        p = find(people, disp, info.get("code", ""))
        if p is None:
            problems.append(f"'{disp}' is in the attendance but not in the staff list (no salary known). Add them with staff.")
            continue
        seen_ids.add(id(p))
        a = _person_month(info, att["kind"], y, m, r, span)
        salary, allow = _d(p.get("salary")), _d(p.get("allowance"))
        if salary <= 0:
            problems.append(f"{p['name']} has no salary in the staff list.")
        per_day = _per_day(salary, r, ndays)
        unpaid_leave = max(0.0, a["leave"] - float(r.get("paid_leaves_per_month") or 0))
        late_days = (a["late"] // int(r["lates_per_day"])) if int(r.get("lates_per_day") or 0) > 0 else 0
        cut_days = a["absent"] + unpaid_leave + a["half"] * 0.5 + late_days
        cut = _d(per_day * Decimal(str(cut_days)))
        hourly = per_day / Decimal(str(max(1.0, (_mins(_time(r["end"])) - _mins(_time(r["start"]))) / 60)))
        ot_on = r.get("overtime") and str(p.get("overtime", "yes")).lower() not in ("no", "false", "0")
        ot_pay = _d(hourly * Decimal(a["ot_min"]) / 60 * Decimal(str(r.get("overtime_multiplier") or 1))) if ot_on else _d(0)
        adv = _d(p.get("advance"))
        inst = min(adv, _d(p.get("installment")) if _d(p.get("installment")) > 0 else adv) if adv > 0 else _d(0)
        tax = _d(0)
        if str(r.get("tax", "off")).lower() == "slabs" and str(p.get("tax", "yes")).lower() not in ("no", "false", "0"):
            tax = _d(annual_tax((salary + allow) * 12, r) / 12)
        elif (salary + allow) * 12 > Decimal(600000):
            problems.append(f"{p['name']} earns over Rs 600,000 a year, so income tax may apply. Tax is off in the payroll "
                            "rules (turn on with payroll_rules tax=slabs).")
        eobi = _d(r.get("eobi_employee") or 0)
        gross = salary + allow + ot_pay
        net = _d(gross - cut - inst - tax - eobi)
        if net < 0:
            problems.append(f"{p['name']}: deductions are more than the pay ({net}). Check absences and the advance.")
        if a["missing_punch"]:
            problems.append(f"{p['name']}: only one punch on {', '.join(a['missing_punch'][:6])} (counted present, no overtime). "
                            "Check with them.")
        if a["absent"] >= max(5, a["working"] / 2):
            problems.append(f"{p['name']}: absent {a['absent']:g} of {a['working']} working days. Check the attendance is complete.")
        row = [p.get("code", ""), p["name"], a["working"], a["present"], a["absent"], a["leave"], a["late"], late_days,
               a["half"], round(a["ot_min"] / 60, 2), float(salary), float(allow), float(ot_pay), float(cut), float(inst),
               float(tax), float(eobi), float(net), p.get("bank", ""), p.get("iban", "")]
        rows.append(row)
        daily += [[p["name"]] + d for d in a["daily"]]
        if p.get("iban"):
            transfers.append([p["name"], p.get("bank", ""), p.get("iban", ""), float(net), f"Salary {label}"])
        else:
            problems.append(f"{p['name']} has no IBAN/account, so they're left out of the bank transfer list (pay in cash?).")
        slips_data.append({"p": p, "a": a, "salary": salary, "allow": allow, "ot": ot_pay, "cut": cut, "cut_days": cut_days,
                           "late_days": late_days, "inst": inst, "tax": tax, "eobi": eobi, "net": net, "gross": gross})
    for p in people:
        if id(p) not in seen_ids:
            problems.append(f"{p['name']} is on the staff list but not in this attendance (left out).")
    if not rows:
        raise ValueError("No one in the attendance matched the staff list. Add staff first (staff tool, or import a sheet "
                         "with Name and Salary).\n" + "\n".join(problems[:10]))
    rid = f"{y}-{m:02d}-" + uuid.uuid4().hex[:4]
    files = _write(rid, label, rows, daily, transfers, problems, slips_data, out, slips, r)
    total = sum((_d(x[17]) for x in rows), Decimal(0))
    run_rec = {"id": rid, "month": label, "created": time.time(), "origin": att["origin"], "kind": att["kind"],
               "files": files, "total_net": str(total), "people": len(rows), "problems": problems,
               "installments": {s["p"]["name"]: str(s["inst"]) for s in slips_data if s["inst"] > 0}, "closed": False}
    d = data_dir() / "payroll"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rid}.json").write_text(json.dumps(run_rec, ensure_ascii=False, indent=1), encoding="utf-8")
    run_rec["rows"] = rows
    return run_rec


def _write(rid, label, rows, daily, transfers, problems, slips_data, out, slips, r) -> dict:
    from ..office import business, excel, out_path, pdf

    cols = ["Code", "Name", "Working days", "Present", "Absent", "Leave", "Lates", "Late days cut", "Half days",
            "Overtime hours", "Salary", "Allowance", "Overtime pay", "Absence cut", "Advance cut", "Tax", "EOBI",
            "Net pay", "Bank", "IBAN / account"]
    money_cols = ["Salary", "Allowance", "Overtime pay", "Absence cut", "Advance cut", "Tax", "EOBI", "Net pay"]
    sheets = [
        {"name": "Salary sheet", "columns": cols, "rows": rows, "totals": money_cols + ["Overtime hours"]},
        {"name": "Daily attendance", "columns": ["Name", "Date", "Day", "In", "Out", "Hours", "Status", "Late min", "Overtime min"],
         "rows": daily},
        {"name": "Bank transfer", "columns": ["Name", "Bank", "IBAN / account", "Amount", "Narration"], "rows": transfers,
         "totals": ["Amount"]},
        {"name": "Check these", "columns": ["Check"], "rows": [[x] for x in problems] or [["Nothing to check"]]},
        {"name": "Rules used", "columns": ["Rule", "Value"],
         "rows": [[k, json.dumps(v) if isinstance(v, (list, dict)) else str(v)] for k, v in r.items()]},
    ]
    base = out or f"Payroll {label}"
    xp = out_path(base, ".xlsx")
    files = {"workbook": str(excel.build(xp, sheets, f"Payroll {label}").get("path", xp))}
    cp = xp.with_name(xp.stem + " bank transfer.csv")
    import csv

    with cp.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["Name", "Bank", "IBAN / account", "Amount", "Narration"])
        for t in transfers:
            w.writerow([t[0], t[1], t[2], f"{t[3]:.2f}", t[4]])
    files["bank_csv"] = str(cp)
    if slips and slips_data:
        money = business.money
        blocks: list[dict] = []
        for i, s in enumerate(slips_data):
            p, a = s["p"], s["a"]
            if i:
                blocks.append({"type": "page_break"})
            blocks += [
                {"type": "heading", "text": f"Payslip: {label}", "level": 1},
                {"type": "kv", "items": {"Name": p["name"], "Code": p.get("code", "") or "-",
                                         "Designation": p.get("designation", "") or "-", "CNIC": p.get("cnic", "") or "-",
                                         "Account": (p.get("bank", "") + " " + p.get("iban", "")).strip() or "Cash"}},
                {"type": "table", "columns": ["Attendance", "Days"], "rows": [
                    ["Working days", a["working"]], ["Present", a["present"]], ["Absent", a["absent"]],
                    ["Leave", a["leave"]], ["Late arrivals", a["late"]], ["Half days", a["half"]],
                    ["Overtime hours", round(a["ot_min"] / 60, 2)]]},
                {"type": "table", "columns": ["Earnings", "Amount"], "rows": [
                    ["Salary", money(float(s["salary"]))], ["Allowance", money(float(s["allow"]))],
                    ["Overtime", money(float(s["ot"]))], ["Gross", money(float(s["gross"]))]]},
                {"type": "table", "columns": ["Deductions", "Amount"], "rows": [
                    [f"Absence / leave / lates ({s['cut_days']:g} days)", money(float(s["cut"]))],
                    ["Advance / loan installment", money(float(s["inst"]))], ["Income tax", money(float(s["tax"]))],
                    ["EOBI", money(float(s["eobi"]))]]},
                {"type": "heading", "text": f"Net pay: {money(float(s['net']))}", "level": 2},
                {"type": "signature", "title": "Authorised signature"},
            ]
        sp = xp.with_name(xp.stem + " payslips.pdf")
        files["payslips"] = str(pdf.build(sp, "", blocks).get("path", sp))
    return files


def close(rid: str) -> dict:
    """The payroll is final: take this month's advance installments off each person's balance (once)."""
    d = data_dir() / "payroll"
    files = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime) if d.exists() else []
    p = files[-1] if (rid or "last") == "last" and files else d / f"{rid}.json"
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"No payroll run '{rid}'.") from None
    if rec.get("closed"):
        return {"already": True, "changed": {}}
    people = staff()
    changed = {}
    for name, amt in rec.get("installments", {}).items():
        hit = find(people, name)
        if hit:
            left = max(Decimal(0), _d(hit.get("advance")) - _d(amt))
            hit["advance"] = str(left)
            changed[name] = str(left)
    _save("staff.json", people)
    rec["closed"] = True
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"already": False, "changed": changed}
