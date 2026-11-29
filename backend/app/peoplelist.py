"""
People on a list page (LinkedIn connections, search results, followers), read as text and ranked for outreach.

On the PC Zuvo scrolled LinkedIn's connection list a few notches at a time, read screenshots, missed most people and
picked them badly. This reads the whole loaded list from the browser's accessibility tree in one go (name, headline),
scrolls by itself until it has enough or the list ends, and ranks who fits the ask ("recruiters and founders in IT"):

    recruiter / talent / HR ............ 60     founder / CEO / CTO / owner ... 60
    engineering manager, head of tech .. 45     anything else ................. 0
    + works in IT / software / AI ...... 30     (only IT asked and not IT: halved)

Nothing here clicks or types; tools/peoplelist_tools.py does the scrolling and opens a message box when asked.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

# The control that belongs to one person on the page: "Send a message to Volodymyr Proskurovskyi", "Message Ana",
# "Invite Ana Lima to connect", "Follow Ana Lima", "More actions for Ana Lima".
_ANCHORS = [
    re.compile(r"^send a message to (?P<n>.{2,80})$", re.I),
    re.compile(r"^message (?P<n>.{2,80})$", re.I),
    re.compile(r"^invite (?P<n>.{2,80}?) to connect$", re.I),
    re.compile(r"^follow (?P<n>.{2,80})$", re.I),
    re.compile(r"^more actions for (?P<n>.{2,80})$", re.I),
]
_NOISE = re.compile(r"^(message|more|connect|follow|pending|send|remove|view profile|member[’']s (name|occupation)|"
                    r"connected (on|\d).*|\d+(st|nd|rd|th)?( degree connection)?|·|•|status is .*|"
                    r".*mutual connections?.*|open to work|hiring)$", re.I)

_ORG_NAME = re.compile(r"\b(hub|inc|llc|ltd|limited|pvt|solutions|technologies|labs?|group|agency|academy|official|"
                       r"company|studio|systems|consulting|services|network|community|careers|jobs)\b\.?$", re.I)

ROLES = {
    "recruiter": re.compile(r"recruit|talent|hiring|headhunt|sourc(er|ing)|\bhr\b|human resources|people (partner|"
                            r"ops|operations)|staffing|acquisition|gente e gest|recrut|selecci?ón|career", re.I),
    "founder": re.compile(r"founder|\bceo\b|\bcto\b|\bcoo\b|owner|managing director|(?<!vice )\bpresident\b|"
                          r"chief (executive|technology)|entrepreneur|proprietor", re.I),
    # "Vice President of Technology" hires engineers but didn't found the company (it was tagged founder on the PC).
    "manager": re.compile(r"engineering manager|head of (engineering|technology|tech|product|development|it)|\bvp\b|"
                          r"vice president|director of (engineering|technology)|tech(nical)? lead|team lead|it manager", re.I),
}
_IT = re.compile(r"software|\btech\b|technical|technolog|\bit\b|i\.t\.|saas|\bai\b|artificial intelligence|machine learning|"
                 r"\bml\b|developer|development|engineer|cloud|\bdata\b|\bweb\b|\bapps?\b|startup|digital|devops|cyber|"
                 r"full[ -]?stack|frontend|backend|javascript|typescript|python|\.net|react|node", re.I)


@dataclass
class Person:
    name: str
    headline: str = ""
    anchor: str = ""  # the control's name ("Send a message to ..."): open_chat_with finds it again by this
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    parts: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return " ".join(self.name.lower().split())


def wanted_roles(want: str) -> tuple[set[str], bool]:
    """'recruiters and founders in IT' -> ({'recruiter', 'founder'}, it_only=True)."""
    w = (want or "").lower()
    roles = {r for r, rx in (("recruiter", r"recruit|\bhr\b|talent|hiring"), ("founder", r"founder|ceo|owner|cto"),
                             ("manager", r"manager|head of|\blead\b|cto")) if re.search(rx, w)}
    return (roles or {"recruiter", "founder"}), bool(re.search(r"\b(it|tech|software|saas|ai|developer|engineering)\b", w))


def score(headline: str, want: str = "") -> tuple[int, str]:
    """0-100: how well a headline fits who the user wants, and why."""
    roles, it_only = wanted_roles(want)
    h = headline or ""
    points, why = 0, []
    for role in ("recruiter", "founder", "manager"):
        if role in roles and ROLES[role].search(h):
            points = max(points, 45 if role == "manager" else 60)
            why.append(role)
    it = bool(_IT.search(h))
    if it:
        points += 30 if points else 15
        why.append("IT")
    if it_only and not it and points:
        points //= 2
        why.append("not clearly IT")
    return min(100, points), ", ".join(why) or "no match"


def parse(nodes: list[tuple[str, str, tuple[int, int, int, int]]]) -> list[Person]:
    """People from a page's accessibility nodes, in page order: (control type, name, rect) each."""
    people: dict[str, Person] = {}
    items = [r for c, n, r in nodes if c == "ListItem"]
    order: list[Person] = []
    for ctype, name, rect in nodes:
        if ctype not in ("Hyperlink", "Button"):
            continue
        for i, rx in enumerate(_ANCHORS):
            m = rx.match((name or "").strip())
            if not m:
                continue
            who = " ".join(m.group("n").split()).strip(" .")
            if i == 3 or _ORG_NAME.search(who):
                break  # "Follow PromptLab Hub": a company page, not a person
            k = who.lower()
            if k not in people:
                people[k] = Person(who, anchor=name.strip(), rect=rect)
                order.append(people[k])
            elif i <= 1 and not _ANCHORS[0].match(people[k].anchor) and not _ANCHORS[1].match(people[k].anchor):
                people[k].anchor, people[k].rect = name.strip(), rect  # a message control beats "More actions"
            break
    for person in order:
        box = _row(person.rect, items)
        for ctype, name, rect in nodes:
            if ctype not in ("Text", "Hyperlink", "Heading", "Group") or not name or not _inside(rect, box):
                continue
            t = " ".join(name.split())
            low = t.lower()
            if low == person.key or len(t) < 3 or _NOISE.match(t) or any(rx.match(t) for rx in _ANCHORS):
                continue
            if low.startswith(person.key):
                # "Zeeshan Khakwani Technical Recruiter at ..." (a card's whole text): keep what follows the name.
                t = t[len(person.name):].strip(" ,·|-–—")
                if len(t) < 8 or _NOISE.match(t):
                    continue
            if t not in person.parts:
                person.parts.append(t)
        person.headline = max(person.parts, key=len)[:220] if person.parts else ""
    return order


def _row(arect: tuple, items: list[tuple]) -> tuple:
    """The list row a person's control is in; without list rows, a band around it the height of one row."""
    holding = [r for r in items if _inside(arect, r)]
    if holding:
        return min(holding, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
    return (-10_000, arect[1] - 70, 10_000, arect[3] + 40)


def _inside(inner: tuple, outer: tuple) -> bool:
    return outer[0] <= inner[0] + 2 and outer[1] <= inner[1] + 2 and outer[2] >= inner[2] - 2 and outer[3] >= inner[3] - 2


def read_nodes(hwnd: int, budget: float = 3.5, limit: int = 4000) -> list[tuple[str, str, tuple[int, int, int, int]]]:
    """Every list row, link, button and text in the window, as (type, name, rect)."""
    if not IS_WINDOWS or not hwnd:
        return []
    try:
        from pywinauto.uia_element_info import UIAElementInfo
    except Exception:
        return []
    out: list = []
    deadline = time.monotonic() + budget
    try:
        root = UIAElementInfo(hwnd)
        walker = getattr(root, "iter_descendants", None)
        for info in (walker() if walker else root.descendants()):
            if time.monotonic() > deadline or len(out) >= limit:
                break
            try:
                ctype = info.control_type
                if ctype not in ("ListItem", "Hyperlink", "Button", "Text", "Heading", "Group"):
                    continue
                name = (info.name or "").strip()
                if ctype != "ListItem" and not name:
                    continue
                r = info.rectangle
                out.append((ctype, name[:300], (int(r.left), int(r.top), int(r.right), int(r.bottom))))
            except Exception:
                continue
    except Exception:
        logger.debug("people list read failed", exc_info=True)
    return out


def find_control(hwnd: int, anchor_names: list[str], budget: float = 3.0):
    """The UI Automation element (link or button) named one of `anchor_names`, case-insensitive, or None."""
    if not IS_WINDOWS or not hwnd:
        return None
    try:
        from pywinauto.uia_element_info import UIAElementInfo
    except Exception:
        return None
    wanted = {" ".join(a.lower().split()) for a in anchor_names if a}
    deadline = time.monotonic() + budget
    try:
        root = UIAElementInfo(hwnd)
        walker = getattr(root, "iter_descendants", None)
        for info in (walker() if walker else root.descendants()):
            if time.monotonic() > deadline:
                break
            try:
                if info.control_type in ("Hyperlink", "Button") and " ".join((info.name or "").lower().split()) in wanted:
                    return info
            except Exception:
                continue
    except Exception:
        logger.debug("find_control failed", exc_info=True)
    return None
