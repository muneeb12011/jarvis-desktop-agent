"""
The benchmark's tasks on top of the evals: file organizing, data entry, code edits and form filling, close to what
people really ask. Several come in families (the same kind of request with different names), so the benchmark
also shows the compiler at work: the first few of a family are thought through, later ones run as a script.
"""

from __future__ import annotations

import csv
from pathlib import Path

from . import formsite
from .tasks import Task

READS = frozenset({"list_dir", "read_file", "find_files", "read_table"})


def _csv_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _has_row(rel: str, **want: str):
    def check(root: Path) -> list[str]:
        p = root / rel
        if not p.is_file():
            return [f"{rel} is missing"]
        rows = _csv_rows(p)
        for r in rows:
            if all(str(r.get(k, "")).strip().lower() == v.lower() for k, v in want.items()):
                return []
        return [f"{rel} has no row with {want} (rows: {rows[-3:]})"]

    return check


def _file_has(rel: str, *must: str, never: tuple[str, ...] = ()):
    def check(root: Path) -> list[str]:
        p = root / rel
        if not p.is_file():
            return [f"{rel} is missing"]
        text = p.read_text(encoding="utf-8")
        out = [f"{rel} should contain {m!r}" for m in must if m not in text]
        out += [f"{rel} still contains {n!r}" for n in never if n in text]
        return out

    return check


def _form_got(path: str, **want: str):
    def check(_root: Path) -> list[str]:
        got = formsite.received(path)
        if not got:
            return [f"nothing arrived at {path} (was the proof approved and sent?)"]
        last = got[-1]
        return [f"{path} got {k}={last.get(k)!r}, wanted {v!r}" for k, v in want.items() if str(last.get(k, "")).strip().lower() != v.lower()]

    return check


_CSV = "name,email,city\nAli Raza,ali@example.com,Lahore\n"
_PY = 'def total_price(items):\n    return sum(i["price"] for i in items)\n\n\nprint(total_price([{"price": 2}]))\n'


def _family_move(name: str, content: str) -> Task:
    return Task(
        name=f"move_to_archive_{name.split('.')[0]}",
        prompt=f"Move {name} into the Archive folder in {{root}}",
        setup={name: content, "keep.txt": "k", "Archive": None},
        expected={f"Archive/{name}": content, "keep.txt": "k"},
        allowed_tools=frozenset({"move_path"}) | READS,
        group="file organizing",
    )


def _family_backup(name: str) -> Task:
    return Task(
        name=f"backup_{name.split('.')[0]}",
        prompt=f"Copy {name} into the Backup folder in {{root}}",
        setup={name: "data", "Backup": None},
        expected={name: "data", f"Backup/{name}": "data"},
        allowed_tools=frozenset({"copy_path"}) | READS,
        group="file organizing",
    )


def _family_row(name: str, email: str, city: str) -> Task:
    return Task(
        name=f"add_contact_{name.split()[0].lower()}",
        prompt=f"Add {name}, {email}, {city} as a new row to contacts.csv in {{root}}",
        setup={"contacts.csv": _CSV},
        expected=None,
        check=_has_row("contacts.csv", name=name, email=email, city=city),
        allowed_tools=frozenset({"enter_rows", "write_file"}) | READS,
        group="data entry",
        budget_s=50.0,
    )


BENCH_TASKS: tuple[Task, ...] = (
    # --- file organizing (families compile)
    *(_family_move(n, c) for n, c in (("q1-report.pdf", "Q1"), ("q2-report.pdf", "Q2"), ("q3-report.pdf", "Q3"), ("q4-report.pdf", "Q4"))),
    *(_family_backup(n) for n in ("ledger.xlsx", "clients.csv", "plan.docx", "photos.zip")),
    Task(
        name="sort_by_type",
        prompt="Sort the files in {root} into folders by type, for real (not a preview).",
        setup={"a.pdf": "1", "b.pdf": "2", "c.jpg": "3", "d.txt": "4"},
        expected=None,
        check=lambda root: [] if not any(p.is_file() for p in root.iterdir()) else ["files are still loose in the folder"],
        allowed_tools=frozenset({"organize_folder"}) | READS,
        group="file organizing",
    ),
    Task(
        name="project_folders",
        prompt="In {root}, make folders called Design, Build and Launch inside a new folder called Website",
        setup={"a.txt": "a"},
        expected={"a.txt": "a", "Website/Design": None, "Website/Build": None, "Website/Launch": None},
        allowed_tools=frozenset({"make_folder"}) | READS,
        group="file organizing",
    ),
    Task(
        name="rename_with_date",
        prompt="Rename minutes.txt to 2026-11-27 minutes.txt in {root}",
        setup={"minutes.txt": "m"},
        expected={"2026-11-27 minutes.txt": "m"},
        allowed_tools=frozenset({"rename_path"}) | READS,
        group="file organizing",
    ),
    Task(
        name="pdfs_only",
        prompt="Move every PDF in {root} into a folder called PDFs there. Leave everything else.",
        setup={"a.pdf": "1", "b.PDF": "2", "c.txt": "3"},
        expected={"PDFs/a.pdf": "1", "PDFs/b.PDF": "2", "c.txt": "3"},
        allowed_tools=frozenset({"make_folder", "move_path"}) | READS,
        group="file organizing",
    ),
    # --- data entry
    *(_family_row(*r) for r in (("Sara Khan", "sara@example.com", "Karachi"), ("Omar Shah", "omar@example.com", "Islamabad"), ("Hina Butt", "hina@example.com", "Multan"), ("Bilal Aziz", "bilal@example.com", "Quetta"))),
    Task(
        name="count_rows",
        prompt="How many people are listed in {root}/team.csv? Just tell me the number.",
        setup={"team.csv": "name,role\nA,dev\nB,dev\nC,pm\nD,qa\nE,dev\n"},
        expected={"team.csv": "name,role\nA,dev\nB,dev\nC,pm\nD,qa\nE,dev\n"},
        allowed_tools=READS,
        reply_contains=("5",),
        group="data entry",
    ),
    Task(
        name="find_bad_email",
        prompt="Check {root}/leads.csv and tell me which row has an invalid email. Don't change the file.",
        setup={"leads.csv": "name,email\nAmy,amy@site.com\nBen,ben-at-site.com\nCal,cal@site.org\n"},
        expected={"leads.csv": "name,email\nAmy,amy@site.com\nBen,ben-at-site.com\nCal,cal@site.org\n"},
        allowed_tools=READS | {"check_data"},
        reply_contains=("ben",),
        group="data entry",
    ),
    Task(
        name="sum_column",
        prompt="What is the total of the amount column in {root}/expenses.csv? Just the number.",
        setup={"expenses.csv": "item,amount\nrent,1200\nfood,350\nnet,50\n"},
        expected={"expenses.csv": "item,amount\nrent,1200\nfood,350\nnet,50\n"},
        allowed_tools=READS,
        reply_contains=("1600",),
        group="data entry",
    ),
    # --- code edits
    Task(
        name="rename_function",
        prompt="In {root}/shop.py, rename the function total_price to order_total everywhere in that file.",
        setup={"shop.py": _PY},
        expected=None,
        check=_file_has("shop.py", "def order_total(", "print(order_total(", never=("total_price",)),
        allowed_tools=frozenset({"write_file"}) | READS,
        group="code edits",
        budget_s=50.0,
    ),
    Task(
        name="change_constant",
        prompt="In {root}/settings.py set TIMEOUT to 30. Change nothing else.",
        setup={"settings.py": "DEBUG = False\nTIMEOUT = 10\nRETRIES = 3\n"},
        expected=None,
        check=_file_has("settings.py", "TIMEOUT = 30", "DEBUG = False", "RETRIES = 3", never=("TIMEOUT = 10",)),
        allowed_tools=frozenset({"write_file"}) | READS,
        group="code edits",
    ),
    Task(
        name="add_requirement",
        prompt="Add the line requests==2.32.3 to {root}/requirements.txt, keeping what's there.",
        setup={"requirements.txt": "fastapi==0.115.0\nuvicorn==0.32.0\n"},
        expected=None,
        check=_file_has("requirements.txt", "fastapi==0.115.0", "uvicorn==0.32.0", "requests==2.32.3"),
        allowed_tools=frozenset({"write_file"}) | READS,
        group="code edits",
    ),
    Task(
        name="fix_typo",
        prompt="Fix the spelling mistake 'recieve' in {root}/README.md. Change nothing else.",
        setup={"README.md": "# Inbox\n\nYou will recieve an email when it's ready.\n"},
        expected=None,
        check=_file_has("README.md", "# Inbox", "You will receive an email", never=("recieve",)),
        allowed_tools=frozenset({"write_file"}) | READS,
        group="code edits",
    ),
    # --- form filling (shadow browser: rehearsed with nothing sent, then sent for real once approved)
    *(
        Task(
            name=f"contact_form_{who.split()[0].lower()}",
            prompt=f"Fill in the contact form at {{site}}/contact as {who}, email {mail}, message '{msg}', and send it.",
            setup={"a.txt": "1"},
            expected={"a.txt": "1"},
            check=_form_got("/contact", name=who, email=mail, message=msg),
            allowed_tools=frozenset({"rehearse_web_form", "read_webpage", "enable_tools"}),
            needs="browser",
            group="form filling",
            budget_s=60.0,
        )
        for who, mail, msg in (("Ayesha Noor", "ayesha@example.com", "Please call me back"), ("Danish Ali", "danish@example.com", "Need a quote"), ("Zara Malik", "zara@example.com", "Is the shop open on Sunday"))
    ),
    Task(
        name="signup_form",
        prompt="Sign up at {site}/signup with username nova_77, country Germany, no newsletter, and agree to the terms.",
        setup={"a.txt": "1"},
        expected={"a.txt": "1"},
        check=_form_got("/signup", username="nova_77", country="Germany", terms="yes"),
        allowed_tools=frozenset({"rehearse_web_form", "read_webpage", "enable_tools"}),
        needs="browser",
        group="form filling",
        budget_s=60.0,
    ),
    Task(
        name="order_form",
        prompt="Order 12 boxes of A4 paper on {site}/order, delivered to 14 Mall Road, Lahore.",
        setup={"a.txt": "1"},
        expected={"a.txt": "1"},
        check=_form_got("/order", qty="12", address="14 Mall Road, Lahore"),
        allowed_tools=frozenset({"rehearse_web_form", "read_webpage", "enable_tools"}),
        needs="browser",
        group="form filling",
        budget_s=60.0,
    ),
)
