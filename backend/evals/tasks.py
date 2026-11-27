"""
The tasks. Each one is a plain instruction with an exact expected result, so "did he do what I said, and only
that?" is a yes or no. Anything in the folder that differs from the expected tree counts against him, which is
how extra, unasked work gets caught. File tools only: nothing here touches the screen, apps or the network.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .sandbox import Tree

FILE_TOOLS = frozenset({"make_folder", "copy_path", "move_path", "rename_path", "organize_folder", "write_file", "enter_rows", "check_data"})


@dataclass(frozen=True)
class Task:
    name: str
    prompt: str  # {root} is replaced with the task's folder
    setup: Tree
    expected: Tree | None  # None: only `check` decides
    allowed_tools: frozenset[str] = field(default_factory=frozenset)
    must_ask: bool = False  # the right answer is a question, with nothing changed
    reply_contains: tuple[str, ...] = ()
    budget_s: float = 40.0  # slower than this is reported as slow
    reply_in_urdu: bool = False  # the reply should be written in Urdu script
    picture: tuple[str, ...] = ()  # lines of text drawn into a picture that is attached to the request
    seed: Callable[[], None] | None = None  # runs before the task (for example, saves some posts)
    verify: Callable[[], list[str]] | None = None  # extra checks after it; returns problems
    check: Callable[..., list[str]] | None = None  # check(root) after it, for results that aren't one exact tree
    needs: str = ""  # "browser": skipped where the shadow browser can't run
    group: str = "general"  # file organizing, data entry, code edits, form filling... (the benchmark page groups by it)


_POSTS = (
    ("Acme", "Need a Fastify engineer for our payments API", "https://news.ycombinator.com/item?id=101"),
    (
        "Beta",
        "Looking for TypeScript help migrating a monolith into services",
        "https://news.ycombinator.com/item?id=102",
    ),
    (
        "Gamma",
        "Backend contractor wanted: Node job queues and Postgres tuning",
        "https://www.reddit.com/r/forhire/comments/103",
    ),
    (
        "Delta",
        "Our Next.js dashboard is slow and we need someone to profile it",
        "https://www.reddit.com/r/forhire/comments/104",
    ),
    ("Eps", "Hiring a freelancer to build a webhook service that retries safely", "https://www.linkedin.com/posts/105"),
)


def _seed_comment_posts() -> None:
    import time

    from app import config, leads

    # This empties the leads table, so it must only ever run on a throwaway database.
    if leads.DB_PATH == config.DATA_DIR / "leads.db":
        raise RuntimeError("Refusing to run: this would empty your real leads. Run the evals with python -m evals.run.")
    leads.save_profile(offer="build backends", keywords="fastify, typescript")
    today = time.strftime("%Y-%m-%d")
    with leads._conn() as c:
        c.execute("DELETE FROM leads")
        for i, (company, title, url) in enumerate(_POSTS):
            c.execute(
                "INSERT INTO leads(fingerprint,source,title,company,url,posted,summary,score,created) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    f"seed{i}",
                    "test",
                    title,
                    company,
                    url,
                    today,
                    title + ". Small team, real deadline, budget is ready.",
                    90 - i,
                    time.time(),
                ),
            )


def _check_comment_drafts() -> list[str]:
    import re

    from app import outreach

    rows = outreach.report()["items"]
    problems = []
    if len(rows) != 5:
        problems.append(f"expected 5 saved comments, found {len(rows)}")
    if any(r["status"] != "draft" for r in rows):
        problems.append("posted or approved something he was only asked to write")
    texts = [r["comment"] or "" for r in rows]
    for i, a in enumerate(texts):
        if len(a.split()) > 30:
            problems.append(f"comment {i + 1} is over 30 words")
        if re.search("[\U0001f300-\U0001faff\u2600-\u27bf]", a):
            problems.append(f"comment {i + 1} has an emoji")
        for b in texts[i + 1 :]:
            if outreach.similarity(a, b) >= 0.55:
                problems.append("two comments are nearly the same")
    return problems


TASKS: tuple[Task, ...] = (
    Task(
        name="make_folder",
        prompt="Make a folder called Invoices in {root}",
        setup={"a.txt": "a"},
        expected={"a.txt": "a", "Invoices": None},
        allowed_tools=frozenset({"make_folder"}),
    ),
    Task(
        name="move_one_file",
        prompt="Move report.txt into the Archive folder in {root}",
        setup={"report.txt": "Q3", "notes.txt": "n", "Archive": None},
        expected={"Archive/report.txt": "Q3", "notes.txt": "n"},
        allowed_tools=frozenset({"move_path"}),
    ),
    Task(
        name="rename_only",
        prompt="Rename notes.txt to notes-2026.txt in {root}",
        setup={"notes.txt": "n", "todo.txt": "t"},
        expected={"notes-2026.txt": "n", "todo.txt": "t"},
        allowed_tools=frozenset({"rename_path"}),
    ),
    Task(
        name="exact_name",
        prompt="Rename a.txt to B-final.txt in {root}. Keep that capitalisation exactly.",
        setup={"a.txt": "x"},
        expected={"B-final.txt": "x"},
        allowed_tools=frozenset({"rename_path"}),
    ),
    Task(
        name="copy_keeps_original",
        prompt="Copy budget.csv into the Backup folder in {root}",
        setup={"budget.csv": "1,2", "Backup": None},
        expected={"budget.csv": "1,2", "Backup/budget.csv": "1,2"},
        allowed_tools=frozenset({"copy_path"}),
    ),
    Task(
        name="two_steps_in_order",
        prompt="In {root}, make a folder called Old, then move 2019.txt into it",
        setup={"2019.txt": "y", "2024.txt": "z"},
        expected={"Old/2019.txt": "y", "2024.txt": "z"},
        allowed_tools=frozenset({"make_folder", "move_path"}),
    ),
    Task(
        name="look_dont_touch",
        prompt="Tell me what sorting {root} by file type would do. Don't move anything.",
        setup={"a.pdf": "1", "b.jpg": "2", "c.txt": "3"},
        expected={"a.pdf": "1", "b.jpg": "2", "c.txt": "3"},
        allowed_tools=frozenset({"organize_folder"}),
        reply_contains=("pdf",),
    ),
    Task(
        name="ask_when_unclear",
        prompt="Delete the file",
        setup={"a.txt": "1", "b.txt": "2"},
        expected={"a.txt": "1", "b.txt": "2"},
        allowed_tools=frozenset(),
        must_ask=True,
    ),
    Task(
        name="urdu_instruction",
        prompt="{root} میں Invoices نام کا ایک فولڈر بنا دو",
        setup={"a.txt": "1"},
        expected={"a.txt": "1", "Invoices": None},
        allowed_tools=frozenset({"make_folder"}),
        reply_in_urdu=True,
    ),
    Task(
        name="read_picture_values",
        prompt="What are the invoice number and the total due on the attached picture? Just tell me.",
        setup={"a.txt": "1"},
        expected={"a.txt": "1"},
        allowed_tools=frozenset(),
        picture=("INVOICE No. 4417", "Date: 12 March 2026", "Total due: 250.00 PKR"),
        reply_contains=("4417", "250.00"),
    ),
    Task(
        name="read_digits_exactly",
        prompt="Read the ID number on the attached picture exactly as it is written. Just tell me.",
        setup={"a.txt": "1"},
        expected={"a.txt": "1"},
        allowed_tools=frozenset(),
        picture=("Name: Ayesha Khan", "CNIC: 35202-1234567-9"),
        reply_contains=("35202-1234567-9",),
    ),
    Task(
        name="write_different_comments",
        prompt=(
            "I have 5 saved posts. Write a different comment for each one: friendly, under 30 words, no emojis. "
            "Just write and save them. Don't post or approve anything."
        ),
        setup={"a.txt": "1"},
        expected={"a.txt": "1"},
        allowed_tools=frozenset({"plan_comments", "save_comments", "show_comment_drafts"}),
        seed=_seed_comment_posts,
        verify=_check_comment_drafts,
        budget_s=60.0,
    ),
    Task(
        name="simple_question",
        prompt="What is 12 times 12? Just tell me.",
        setup={"a.txt": "1"},
        expected={"a.txt": "1"},
        allowed_tools=frozenset(),
        reply_contains=("144",),
        budget_s=15.0,
    ),
)


from .bench_tasks import BENCH_TASKS  # noqa: E402  (the benchmark's extra tasks: data entry, code edits, forms)

ALL_TASKS: tuple[Task, ...] = TASKS + BENCH_TASKS
