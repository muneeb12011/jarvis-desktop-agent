"""
Direction: help for people who don't yet know what to aim for (students, people between jobs, anyone unsure).

    1. A few questions: where you are now, what you enjoy, what you're good at, how much time you have, limits
       (money, only a phone/laptop, language), and what you want out of it (a job, clients, a skill, a degree).
    2. Three paths that fit those answers, each with why it fits, what the work is like day to day, the first three
       steps, the skills to learn, free places to learn them, and a 4-week plan. One AI call when an AI is set up.
       Without one, the same shape comes from a built-in list of paths matched to your answers, so it always works.
    3. You pick one. Zuvo keeps it: the plan's tasks can be ticked off, the briefing gives you today's step, Feeds
       starts finding posts for that path, and your profile's focus gets the path so everything else uses it.
    4. Re-plan any time: your answers, progress and what you've ticked go back in, so the next plan builds on it.

Stored in DATA_DIR/direction.json. Nothing leaves the PC except the one AI call with your answers.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from . import config, sense

logger = logging.getLogger(__name__)

BRAIN: Callable[[], Any] | None = None  # main.py sets this
_lock = threading.RLock()
_path_override = None

QUESTIONS = [
    {"id": "stage", "q": "Where are you right now?", "type": "choice",
     "options": ["In school", "In college or university", "Just graduated", "Working, want a change", "Between jobs", "Freelancing", "Not sure"]},
    {"id": "enjoy", "q": "What do you enjoy, even when nobody asks you to?", "type": "multi",
     "options": ["Building things", "Solving puzzles", "Design and visuals", "Writing", "Talking to people", "Helping or teaching",
                 "Numbers and money", "Organising things", "Games", "Science and how things work", "Videos and social media", "Selling and business"]},
    {"id": "good_at", "q": "What are you good at, or what do people ask you for help with?", "type": "text"},
    {"id": "interests", "q": "Topics you're curious about (any, comma separated)", "type": "text"},
    {"id": "want", "q": "What do you want most in the next year?", "type": "choice",
     "options": ["A first job", "A better job", "Freelance clients", "My own business", "A skill I'm proud of", "Pick what to study", "Not sure yet"]},
    {"id": "hours", "q": "Hours a week you can give it", "type": "choice", "options": ["Under 5", "5 to 10", "10 to 20", "20+"]},
    {"id": "limits", "q": "Anything that limits you? (money, only a phone, internet, language, family...)", "type": "text"},
]

# The fallback when no AI is set up: paths matched to answers by words. Every path has the same shape the AI returns.
CATALOGUE = [
    {"title": "Web development", "words": "building websites apps puzzles code programming javascript react web",
     "skills": ["HTML and CSS", "JavaScript", "React or Next.js", "Git and GitHub"],
     "learn": [["freeCodeCamp", "https://www.freecodecamp.org/learn"], ["The Odin Project", "https://www.theodinproject.com"], ["MDN Web Docs", "https://developer.mozilla.org"]],
     "search": ["web development", "react", "javascript"], "earn": "Jobs and freelance clients worldwide; a portfolio of 3 real sites matters more than a degree."},
    {"title": "Data and AI", "words": "numbers puzzles science python data ai machine learning statistics analysis",
     "skills": ["Python", "Spreadsheets and SQL", "Statistics basics", "Machine learning with scikit-learn"],
     "learn": [["Kaggle Learn", "https://www.kaggle.com/learn"], ["CS50 Python", "https://cs50.harvard.edu/python"], ["Google Data Analytics (audit)", "https://www.coursera.org/professional-certificates/google-data-analytics"]],
     "search": ["data science", "machine learning", "python"], "earn": "Data analyst roles are a common first step; AI roles grow from there."},
    {"title": "UI/UX design", "words": "design visuals drawing apps people figma art layout",
     "skills": ["Design basics (type, colour, spacing)", "Figma", "User research", "Prototyping"],
     "learn": [["Figma learn", "https://help.figma.com/hc/en-us/categories/360002051613"], ["Google UX Design (audit)", "https://www.coursera.org/professional-certificates/google-ux-design"], ["Laws of UX", "https://lawsofux.com"]],
     "search": ["ux design", "figma", "product design"], "earn": "Product and freelance design work; a case-study portfolio gets you in."},
    {"title": "Content and video", "words": "videos social media writing talking creative youtube editing",
     "skills": ["Scripting and storytelling", "Video editing", "Thumbnails and titles", "Posting consistently"],
     "learn": [["YouTube Creator Academy", "https://www.youtube.com/creators"], ["DaVinci Resolve training", "https://www.blackmagicdesign.com/products/davinciresolve/training"]],
     "search": ["content creation", "video editing", "youtube growth"], "earn": "Editing for creators is the fastest paid start; your own channel grows slower."},
    {"title": "Digital marketing", "words": "selling business social media writing numbers people marketing ads",
     "skills": ["Copywriting", "Social media ads", "SEO basics", "Analytics"],
     "learn": [["Google Digital Garage", "https://learndigital.withgoogle.com/digitalgarage"], ["HubSpot Academy", "https://academy.hubspot.com"]],
     "search": ["digital marketing", "seo", "copywriting"], "earn": "Small businesses everywhere need it; start by running one local shop's pages."},
    {"title": "Cybersecurity", "words": "puzzles games how things work security hacking networks linux",
     "skills": ["Networking basics", "Linux", "Security fundamentals", "Hands-on labs (CTFs)"],
     "learn": [["TryHackMe", "https://tryhackme.com"], ["Professor Messer Security+", "https://www.professormesser.com"], ["OverTheWire", "https://overthewire.org/wargames"]],
     "search": ["cybersecurity", "ctf", "security careers"], "earn": "Entry roles in IT support or a SOC lead to security jobs."},
    {"title": "Teaching and tutoring", "words": "helping teaching talking people explaining school",
     "skills": ["Explaining clearly", "Lesson planning", "One subject you know well", "Online teaching tools"],
     "learn": [["Khan Academy (to master a subject)", "https://www.khanacademy.org"], ["Coursera: Learning How to Learn", "https://www.coursera.org/learn/learning-how-to-learn"]],
     "search": ["online tutoring", "teaching jobs", "edtech"], "earn": "Tutoring pays from week one; it can grow into courses or a school career."},
    {"title": "Business and e-commerce", "words": "selling business numbers organising money shop",
     "skills": ["Finding a product people want", "Simple bookkeeping", "Selling online", "Customer service"],
     "learn": [["Shopify Learn", "https://www.shopify.com/learn"], ["Y Combinator Startup School", "https://www.startupschool.org"]],
     "search": ["ecommerce", "small business", "startups"], "earn": "Start tiny (one product, one channel) and reinvest; keep your costs near zero."},
    {"title": "Writing", "words": "writing reading stories explaining english language",
     "skills": ["Clear writing", "Editing", "A niche topic", "Pitching to clients or publications"],
     "learn": [["Google Technical Writing", "https://developers.google.com/tech-writing"], ["Medium", "https://medium.com"]],
     "search": ["technical writing", "freelance writing", "copywriting"], "earn": "Technical and marketing writing pay well; samples beat certificates."},
    {"title": "Science and health studies", "words": "science how things work helping people biology medicine research",
     "skills": ["Biology and chemistry basics", "Study habits", "Entrance-exam prep", "Research reading"],
     "learn": [["Khan Academy science", "https://www.khanacademy.org/science"], ["edX", "https://www.edx.org"]],
     "search": ["medical studies", "biotech", "science careers"], "earn": "A degree path; check your country's entrance exams and scholarships early."},
]


def use_path(path) -> None:
    global _path_override
    _path_override = path


def _path():
    return _path_override or (config.DATA_DIR / "direction.json")


def load() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _clean(v: Any, n: int = 300) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", str(v or ""))).strip()[:n]


def clean_answers(answers: dict) -> dict:
    out: dict = {}
    for q in QUESTIONS:
        v = answers.get(q["id"])
        if q["type"] == "multi":
            v = [o for o in (v if isinstance(v, list) else []) if o in q["options"]][:8]
        elif q["type"] == "choice":
            v = v if v in q["options"] else ""
        else:
            v = _clean(v, 300)
        out[q["id"]] = v
    return out


# ------------------------------------------------------------------ the paths


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", (text or "").lower()) if len(w) > 2}


def _plan_for(p: dict, answers: dict) -> list[dict]:
    hours = answers.get("hours") or "5 to 10"
    light = hours == "Under 5"
    s = p["skills"]
    return [
        {"week": 1, "goal": f"Try {p['title'].lower()} for real", "tasks": [
            f"Spend {'2' if light else '5'} hours on the first lessons of {p['learn'][0][0]}",
            f"Watch or read 3 stories of people who work in {p['title'].lower()}",
            "Write down what you liked and what bored you"]},
        {"week": 2, "goal": f"Basics of {s[0]}", "tasks": [f"Finish the {s[0]} basics", "Make one tiny thing with it and save it",
                                                             "Ask one person who does this work one question"]},
        {"week": 3, "goal": f"Add {s[1]}", "tasks": [f"Learn the core of {s[1]}", "Build a small project that uses both skills",
                                                     "Share it with one friend for feedback"]},
        {"week": 4, "goal": "Show it and decide", "tasks": ["Polish your project and put it online (GitHub, Behance, a post)",
                                                           "Look at 5 real job or client posts for this path",
                                                           "Decide: keep going, or try the next path"]},
    ]


def _roadmap_of(raw: Any) -> list[dict]:
    out = []
    for r in raw if isinstance(raw, list) else []:
        if isinstance(r, dict) and r.get("stage"):
            out.append({"stage": _clean(r["stage"], 60), "goal": _clean(r.get("goal"), 200),
                        "skills": [_clean(x, 60) for x in (r.get("skills") or [])[:6]], "project": _clean(r.get("project"), 200),
                        "weeks": max(1, min(int(r.get("weeks") or 4), 52))})
    return out[:6]


def default_roadmap(skills: list[str], title: str) -> list[dict]:
    """Beginner to mastery in stages; each stage ends with a project that proves it."""
    sk = list(skills) + ["the tools professionals use"] * 4
    return [
        {"stage": "Foundations", "goal": f"Understand the basics of {title.lower()} and finish small exercises",
         "skills": sk[:2], "project": "A tiny project you can show a friend", "weeks": 4},
        {"stage": "Building", "goal": "Make real things on your own, without following a tutorial step by step",
         "skills": sk[2:4], "project": "Two projects that solve a real problem for someone", "weeks": 8},
        {"stage": "Ready for work", "goal": "Get your first job, internship or paying client",
         "skills": ["A portfolio of your 3 best projects", "Talking about your work", "Applying and pitching"],
         "project": "Portfolio online + 20 applications or pitches", "weeks": 8},
        {"stage": "Professional", "goal": "Do the work well for others: reliable, on time, getting better",
         "skills": ["Working with a team or clients", "Best practices", "One specialism"], "project": "A project for a real client or employer", "weeks": 24},
        {"stage": "Mastery", "goal": "Be the person others ask: go deep, teach, lead",
         "skills": ["Deep expertise in your specialism", "Mentoring others", "Sharing what you learn"],
         "project": "Teach or publish something others use", "weeks": 52},
    ]


def catalogue_paths(answers: dict, n: int = 3) -> list[dict]:
    want = _words(" ".join(answers.get("enjoy") or []) + " " + (answers.get("good_at") or "") + " " + (answers.get("interests") or ""))
    scored = []
    for i, p in enumerate(CATALOGUE):
        score = len(want & _words(p["words"] + " " + p["title"]))
        scored.append((score, -i, p))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    out = []
    for score, _, p in scored[:n]:
        hit = sorted(want & _words(p["words"] + " " + p["title"]))[:3]
        out.append({
            "title": p["title"],
            "why": ("You said you enjoy " + ", ".join(hit) + ".") if hit else "A broad, beginner-friendly path worth trying.",
            "day_to_day": "",
            "first_steps": [f"Start {p['learn'][0][0]} today (free)", f"Learn {p['skills'][0]}", "Make one small thing and show someone"],
            "skills": p["skills"], "learn": [{"title": t, "url": u} for t, u in p["learn"]], "earning": p["earn"],
            "plan": _plan_for(p, answers), "search": p["search"], "roadmap": default_roadmap(p["skills"], p["title"]),
        })
    return out


_SYSTEM = """You are a kind, practical career and study guide. The person may be a student or someone without a clear goal.
From their answers, suggest exactly 3 different paths that fit THEM (their enjoyment, strengths, time, limits, country if given).
Be concrete and honest; no hype, no guarantees. Prefer free resources. Answer ONLY with JSON:
{"paths":[{"title":"short name","why":"2 sentences tied to their answers","day_to_day":"1 sentence",
"first_steps":["3 tiny steps they can do this week"],"skills":["4 skills"],
"learn":[{"title":"free resource","url":"https://..."}],"earning":"1 honest sentence on jobs/income where they live",
"plan":[{"week":1,"goal":"...","tasks":["2-4 small tasks"]}, ... 4 weeks],"search":["2-3 short search phrases for news about this path"],
"roadmap":[{"stage":"Foundations","goal":"...","skills":["..."],"project":"one milestone project that proves the stage","weeks":6},
  ... 4 or 5 stages from complete beginner to job/client-ready to mastery]}]}"""


def _validate(paths: Any) -> list[dict]:
    out = []
    for p in paths if isinstance(paths, list) else []:
        if not isinstance(p, dict) or not p.get("title"):
            continue
        plan = []
        for w in (p.get("plan") or [])[:6]:
            if isinstance(w, dict):
                plan.append({"week": int(w.get("week") or len(plan) + 1), "goal": _clean(w.get("goal"), 120),
                             "tasks": [_clean(t, 160) for t in (w.get("tasks") or [])[:5] if _clean(t)]})
        learn = [{"title": _clean(r.get("title"), 80), "url": _clean(r.get("url"), 300)}
                 for r in (p.get("learn") or [])[:5] if isinstance(r, dict) and str(r.get("url", "")).startswith("https://")]
        out.append({
            "title": _clean(p["title"], 60), "why": _clean(p.get("why"), 400), "day_to_day": _clean(p.get("day_to_day"), 300),
            "first_steps": [_clean(s, 160) for s in (p.get("first_steps") or [])[:3]],
            "skills": [_clean(s, 60) for s in (p.get("skills") or [])[:6]], "learn": learn,
            "earning": _clean(p.get("earning"), 300), "plan": plan,
            "search": [_clean(s, 40) for s in (p.get("search") or [])[:3] if _clean(s)],
            "roadmap": _roadmap_of(p.get("roadmap")) or default_roadmap(p.get("skills") or [], _clean(p["title"], 60)),
        })
    return out[:3]


def suggest(answers: dict, brain=None) -> dict:
    """Three paths for these answers. Uses one AI call when possible, else the built-in list. Saves them."""
    answers = clean_answers(answers)
    paths: list[dict] = []
    source = "built-in"
    b = brain or (BRAIN() if BRAIN else None)
    if b is not None:
        try:
            d = load()
            context = ""
            if d.get("chosen"):
                done = sum(t["done"] for w in d["chosen"]["plan"] for t in w["tasks"])
                context = f"\nThey tried '{d['chosen']['title']}' before and finished {done} tasks."
            turn = b.complete(_SYSTEM, [{"role": "user", "text": "Answers: " + json.dumps(answers, ensure_ascii=False) +
                                         (f"\nCity: {config.HOME_CITY}" if config.HOME_CITY else "") + context}], [])
            m = re.search(r"\{.*\}", getattr(turn, "text", "") or "", re.S)
            paths = _validate(json.loads(m.group(0)).get("paths")) if m else []
            source = "ai" if paths else source
        except Exception:
            logger.info("direction: the AI answer couldn't be used; using the built-in paths", exc_info=True)
    if len(paths) < 3:
        have = {p["title"].lower() for p in paths}
        paths += [p for p in catalogue_paths(answers, 5) if p["title"].lower() not in have][: 3 - len(paths)]
    with _lock:
        d = load()
        d.update({"answers": answers, "paths": paths, "suggested": time.time(), "source": source})
        _save(d)
    return {"paths": paths, "source": source}


def choose(index: int) -> dict:
    with _lock:
        d = load()
        paths = d.get("paths") or []
        if not 0 <= index < len(paths):
            raise ValueError("pick one of the suggested paths")
        p = paths[index]
        chosen = {**p, "chosen_at": time.time(), "stage": 0,
                  "plan": [{**w, "tasks": [{"text": t, "done": False} for t in w["tasks"]]} for w in p["plan"]]}
        d["chosen"] = chosen
        _save(d)
    try:  # everything else (feeds, briefing, memory) now knows the goal
        from . import user_profile

        focus = user_profile.get().get("focus", [])
        if p["title"] not in focus:
            user_profile.update({"focus": [p["title"]] + focus[:9]})
    except Exception:
        logger.debug("profile focus not updated", exc_info=True)
    try:
        from . import memories

        memories.remember(f"Chose the direction '{p['title']}' to work towards (picked in Direction).", kind="project", source="said")
    except Exception:
        logger.debug("memory not saved", exc_info=True)
    return chosen


def set_task(week: int, task: int, done: bool) -> dict:
    with _lock:
        d = load()
        c = d.get("chosen")
        if not c:
            raise ValueError("no direction chosen yet")
        w = next((x for x in c["plan"] if x["week"] == week), None)
        if not w or not 0 <= task < len(w["tasks"]):
            raise ValueError("no such task")
        w["tasks"][task]["done"] = bool(done)
        w["tasks"][task]["at"] = time.time()
        _save(d)
    return progress()


def progress() -> dict:
    c = load().get("chosen")
    if not c:
        return {"chosen": None}
    total = sum(len(w["tasks"]) for w in c["plan"])
    done = sum(t["done"] for w in c["plan"] for t in w["tasks"])
    nxt = next(((w, i, t) for w in c["plan"] for i, t in enumerate(w["tasks"]) if not t["done"]), None)
    days = int((time.time() - c.get("chosen_at", time.time())) // 86400)
    road = c.get("roadmap") or []
    stage = road[min(int(c.get("stage", 0)), len(road) - 1)]["stage"] if road else ""
    return {"chosen": c["title"], "done": done, "total": total, "days": days, "stage": stage, "stage_no": int(c.get("stage", 0)) + 1,
            "stages": len(road),
            "next": {"week": nxt[0]["week"], "index": nxt[1], "text": nxt[2]["text"], "goal": nxt[0]["goal"]} if nxt else None}


def today_step() -> str:
    p = progress()
    if not p["chosen"]:
        return ""
    if not p["next"]:
        return f"You finished this stage of {p['chosen']}. Open Direction and press 'Plan the next stage'."
    return f"{p['chosen']}, week {p['next']['week']}: {p['next']['text']} ({p['done']}/{p['total']} done)"


def search_terms() -> list[str]:
    c = load().get("chosen")
    return list(c.get("search") or [c["title"]]) if c else []


def state() -> dict:
    d = load()
    return {"questions": QUESTIONS, "answers": d.get("answers") or {}, "paths": d.get("paths") or [],
            "source": d.get("source", ""), "chosen": d.get("chosen"), "progress": progress(),
            "ai": bool(BRAIN and BRAIN() is not None), "lessons": ((d.get("chosen") or {}).get("lessons") or {}).get("items", [])}


def prompt_block() -> str:
    step = today_step()
    if not step:
        return ""
    return ("DIRECTION: the user depends on you as their mentor on a path they chose. Today's step: " + step +
            ". When they ask what to do, what to learn, or seem stuck: explain the step simply, find free lessons "
            "(direction_lessons) and offer to open one (open_lesson), check their understanding with a question, and "
            "tick tasks they finish (direction_task). Be encouraging and honest; never leave them without a next step.")


# ------------------------------------------------------------------ mastery: the next stage, and lessons from the internet

_STAGE_SYSTEM = """You plan the next 4 weeks of someone's learning path. Answer ONLY with JSON:
{"plan":[{"week":1,"goal":"...","tasks":["2-4 small, concrete tasks"]}, ... 4 weeks]}
The tasks must move them through the given stage towards its milestone project. Build on what they already finished."""


def next_stage(brain=None) -> dict:
    """The 4-week plan is done: plan the next stage of the roadmap (AI when set up, else from the roadmap itself)."""
    with _lock:
        d = load()
        c = d.get("chosen")
        if not c:
            raise ValueError("no direction chosen yet")
        road = c.get("roadmap") or default_roadmap(c.get("skills") or [], c["title"])
        nxt = min(int(c.get("stage", 0)) + 1, len(road) - 1)
        st = road[nxt]
    plan: list[dict] = []
    b = brain or (BRAIN() if BRAIN else None)
    if b is not None:
        try:
            finished = [t["text"] for w in c["plan"] for t in w["tasks"] if t["done"]][-12:]
            turn = b.complete(_STAGE_SYSTEM, [{"role": "user", "text": json.dumps(
                {"path": c["title"], "stage": st, "finished_before": finished}, ensure_ascii=False)}], [])
            m = re.search(r"\{.*\}", getattr(turn, "text", "") or "", re.S)
            raw = json.loads(m.group(0)).get("plan") if m else []
            plan = [{"week": i + 1, "goal": _clean(w.get("goal"), 120), "tasks": [_clean(t, 160) for t in (w.get("tasks") or [])[:5] if _clean(t)]}
                    for i, w in enumerate(raw[:6]) if isinstance(w, dict)]
        except Exception:
            logger.info("direction: next-stage AI plan failed; using the roadmap", exc_info=True)
    if not plan:
        sk = (st.get("skills") or ["the next skill"]) + ["practice"] * 3
        plan = [{"week": 1, "goal": f"Start {st['stage']}: {sk[0]}", "tasks": [f"Find a free course on {sk[0]} (see lessons) and do 3 lessons", "Write down 3 things you learned"]},
                {"week": 2, "goal": f"Practise {sk[0]}", "tasks": [f"Make something small with {sk[0]}", "Get feedback from one person"]},
                {"week": 3, "goal": f"Add {sk[1]}", "tasks": [f"Learn the core of {sk[1]}", f"Start the milestone: {st.get('project', 'a project')}"]},
                {"week": 4, "goal": "Finish the milestone", "tasks": [f"Finish: {st.get('project', 'your project')}", "Share it publicly", "Note what was hardest"]}]
    with _lock:
        d = load()
        c = d["chosen"]
        c.setdefault("history", []).append({"stage": c.get("stage", 0), "plan": c["plan"], "ended": time.time()})
        c["history"] = c["history"][-10:]
        c["stage"] = nxt
        c["plan"] = [{**w, "tasks": [{"text": t, "done": False} for t in w["tasks"]]} for w in plan]
        c.pop("lessons", None)
        _save(d)
    return c


SEARCH: Callable | None = None  # tests replace this; default = DuckDuckGo through tools.web.web_search
_RESULT = re.compile(r"^- (.+?)\n  (https?://\S+)\n  (.*)$", re.M)
_GOOD_SITES = re.compile(r"(youtube\.com|youtu\.be|freecodecamp|khanacademy|coursera|edx\.org|mozilla\.org|w3schools|"
                         r"theodinproject|kaggle|dev\.to|medium\.com|geeksforgeeks|docs\.|realpython|cs50|harvard|mit\.edu|"
                         r"udemy|tryhackme|figma|hubspot|google\.com/|microsoft\.com/learn|learn\.)", re.I)


def _search(q: str) -> list[dict]:
    if SEARCH:
        return SEARCH(q)
    from .tools.web import web_search

    return [{"title": m.group(1).strip(), "url": m.group(2).strip(), "snippet": m.group(3).strip()} for m in _RESULT.finditer(str(web_search(q, 8)))]


def find_lessons(force: bool = False) -> list[dict]:
    """Free lessons on the internet for the next step: a video, a course, an article. Cached per step. Blocking."""
    p = progress()
    if not p["chosen"] or not p["next"]:
        return []
    step = p["next"]["text"]
    c = load()["chosen"]
    cached = c.get("lessons") or {}
    if not force and cached.get("step") == step and cached.get("items"):
        return cached["items"]
    topic = re.sub(r"^(learn|finish|start|practise|practice|spend \d+ hours on|make|add)( the)?( core of| basics of| first lessons of)?\s+", "", step, flags=re.I)
    topic = f"{topic} {c['title']}" if c["title"].lower().split()[0] not in topic.lower() else topic
    queries = [f"{topic} tutorial for beginners free", f"{topic} youtube course", f"{topic} guide"]
    seen, items = set(), []
    for q in queries:
        try:
            results = _search(q[:120])
        except Exception:
            logger.info("lesson search failed", exc_info=True)
            continue
        for r in results:
            url = r["url"]
            if not url.startswith("https://") or url in seen:
                continue
            seen.add(url)
            if not sense.keep(url, f"{r.get('title', '')} {r.get('snippet', '')}")[0]:
                continue  # fake sites, scams and "get rich quick" pages are never offered as lessons
            kind = "video" if re.search(r"youtube\.com|youtu\.be", url) else "course" if re.search(r"course|coursera|edx|udemy|freecodecamp|khanacademy|cs50", url, re.I) else "read"
            items.append({"title": _clean(r["title"], 140), "url": url, "kind": kind,
                          "good": bool(_GOOD_SITES.search(url)) or sense.source_quality(url)[0] >= 0.85})
    items.sort(key=lambda i: (not i["good"], -sense.source_quality(i["url"])[0], ["video", "course", "read"].index(i["kind"])))
    picked: list[dict] = []
    for kind in ("video", "course", "read"):  # one of each first, then the rest
        picked += [i for i in items if i["kind"] == kind][:1]
    picked += [i for i in items if i not in picked]
    picked = picked[:6]
    with _lock:
        d = load()
        if d.get("chosen"):
            d["chosen"]["lessons"] = {"step": step, "items": picked, "at": time.time()}
            _save(d)
    return picked
