"""Find, rank and follow up on leads from public sources. Drafts only: nothing here sends a message."""

from __future__ import annotations

from .. import leads
from . import ToolResult, tool

_NEED_PROFILE = (
    "Before I look, I need three things from you, in your own words: what you sell (one or two sentences), who you "
    "sell to, and which countries you want clients in (or 'anywhere'). Also a few words that mark a good lead "
    "(skills, technologies, kinds of project) and any that mean 'not for me'. Ask the user, then call "
    "set_lead_profile with their answers."
)


def _line(lead: dict) -> str:
    mail = f" | {lead['email']}" if lead.get("email") else ""
    return f"[{lead['id']}] {lead['score']:>3}  {lead['company'] or '?'}: {lead['title'][:90]}  ({lead['source']}, {lead['status']}){mail}\n      {lead['url']}"


@tool(
    "set_lead_profile",
    "Save what the user sells and who they want as clients, so lead finding can score posts against it. Call this "
    "after asking the user what they sell, to whom, in which countries, and what words mean a good or bad lead.",
    {
        "offer": {"type": "string", "description": "What they sell, in their words, starting with a verb: 'build ...'"},
        "keywords": {
            "type": "string",
            "description": "Comma-separated skills/technologies/project words that mean a good lead",
        },
        "avoid": {"type": "string", "description": "Comma-separated words that mean a bad lead"},
        "audience": {"type": "string", "description": "Who they sell to"},
        "countries": {"type": "string", "description": "Comma-separated countries wanted, empty for anywhere"},
        "goal": {
            "type": "string",
            "description": "What they are looking for: 'clients' (people who need their work), 'jobs' (a job for "
            "themselves) or 'both'",
        },
        "work_mode": {"type": "string", "description": "remote, onsite, hybrid or any"},
        "location": {"type": "string", "description": "City for on-site/hybrid work, e.g. 'Lahore'"},
    },
    ["offer", "keywords"],
    category="leads",
    mutates=True,
)
def set_lead_profile(
    offer: str,
    keywords: str,
    avoid: str = "",
    audience: str = "",
    countries: str = "",
    goal: str = "",
    work_mode: str = "",
    location: str = "",
) -> str:
    from .. import fit

    p = leads.save_profile(offer, keywords, avoid, audience, countries)
    leads.save_prefs(
        goal=fit._norm_goal(goal) if goal else "",
        work_mode=fit._norm_mode(work_mode) if work_mode else "",
        location=location,
    )
    w = fit.load_want()
    return (
        f"Saved. Looking for: {', '.join(p.keywords)}. Avoiding: {', '.join(p.avoid) or 'nothing'}. "
        f"Countries: {', '.join(p.countries) or 'anywhere'}. Goal: {w.goal}; work: {w.work_mode}"
        + (f"; location: {w.location}" if w.location else "")
        + ". Posts are now scored against this, and against which leads you keep or skip."
    )


@tool(
    "find_leads",
    "Look for new leads in public places where people are asking for help right now (Hacker News 'Who is hiring', "
    "Remotive, RemoteOK), score them against what the user sells, and save them. Use for 'find me clients', "
    "'any new leads', 'who is hiring for what I do'. Never contacts anyone.",
    {
        "query": {
            "type": "string",
            "description": "Optional: one skill or topic to search for; default uses the saved keywords",
        },
        "refresh": {"type": "boolean", "description": "Fetch again even if searched in the last 6 hours"},
    },
    category="leads",
)
def find_leads(query: str = "", refresh: bool = False) -> ToolResult:
    out = leads.find(queries=[query] if query else None, force=refresh)
    if out.get("need_profile"):
        return ToolResult(_NEED_PROFILE, ok=False)
    rows = out["leads"]
    head = f"{out['added']} new lead(s) saved." if out["added"] else "Nothing new since last time."
    body = "\n".join(_line(r) for r in rows[:15]) or "No lead scored high enough yet."
    notes = ("\n" + "\n".join(out["notes"])) if out["notes"] else ""
    more = (
        "\nThin results. Try find_leads with one of: " + "; ".join(f"'{q}'" for q in out["suggest"])
        + ", or read a social feed searched for these with read_feed."
        if out.get("suggest")
        else ""
    )
    return ToolResult(
        f"{head} Best matches:\n{body}{notes}{more}\nSources keep their own links; open one before contacting anyone."
    )


@tool(
    "list_leads",
    "Show saved leads, best first. Optionally only one status (new, interesting, drafted, approved, contacted, won, skip).",
    {
        "status": {"type": "string"},
        "min_score": {"type": "integer"},
        "limit": {"type": "integer"},
    },
    category="leads",
)
def list_leads(status: str = "", min_score: int = 0, limit: int = 20) -> str:
    rows = leads.list_leads(limit=limit, min_score=min_score, status=status or None)
    return "\n".join(_line(r) for r in rows) or "No leads saved yet. Ask me to find some."


@tool(
    "lead_detail",
    "Everything saved about one lead, including the post text and any draft.",
    {"id": {"type": "integer"}},
    ["id"],
    category="leads",
)
def lead_detail(id: int) -> str:  # noqa: A002 - the model passes "id"
    lead = leads.get_lead(id)
    if not lead:
        return f"No lead with id {id}."
    return (
        f"{lead['company']}: {lead['title']}\nSource: {lead['source']}  {lead['url']}\nScore {lead['score']} ({lead['why']})  "
        f"Status: {lead['status']}\nEmail in the post: {lead['email'] or 'none'}\nNotes: {lead['notes'] or '-'}\n\n"
        f"Post:\n{lead['summary']}\n\nDraft:\n{lead['draft'] or '(none yet)'}"
    )


@tool(
    "draft_outreach",
    "Write a first-contact draft for one lead from what its post actually says, with an opt-out line. It is only a "
    "draft the user reads and approves; this tool cannot send anything. Improve the wording yourself, keep it short "
    "and specific to their post, and keep the opt-out sentence.",
    {"id": {"type": "integer"}},
    ["id"],
    category="leads",
    mutates=True,
)
def draft_outreach(id: int) -> str:  # noqa: A002
    text = leads.draft(id)
    return f"Draft for lead {id} (not sent):\n\n{text}" if text else f"No lead with id {id}."


@tool(
    "update_lead",
    "Change a lead's status (new, interesting, drafted, approved, contacted, won, skip) and optionally add a note. "
    "Mark 'contacted' only when the user says they sent something.",
    {"id": {"type": "integer"}, "status": {"type": "string"}, "note": {"type": "string"}},
    ["id", "status"],
    category="leads",
    mutates=True,
)
def update_lead(id: int, status: str, note: str = "") -> str:  # noqa: A002
    try:
        ok = leads.set_status(id, status, note)
    except ValueError as e:
        return ToolResult(str(e), ok=False)  # type: ignore[return-value]
    learn = {"skip": " Similar posts will rank lower from now on.", "interesting": " Similar posts will rank higher.",
             "contacted": " Similar posts will rank higher.", "won": " Similar posts will rank higher."}
    return f"Lead {id} is now '{status}'.{learn.get(status, '')}" if ok else f"No lead with id {id}."


@tool(
    "add_lead",
    "Save a lead you or the user found elsewhere (a web search result, a referral). Needs a link.",
    {
        "title": {"type": "string"},
        "company": {"type": "string"},
        "url": {"type": "string"},
        "note": {"type": "string", "description": "What they need, in their own words if you have them"},
        "email": {"type": "string", "description": "Only if it is written on the public page"},
    },
    ["title", "company", "url"],
    category="leads",
    mutates=True,
)
def add_lead(title: str, company: str, url: str, note: str = "", email: str = "") -> str:
    return f"Saved as lead {leads.add_manual(title, company, url, note, email=email)}."


@tool(
    "enrich_lead",
    "Open a lead's own public page to look for a contact email or contact page. Respects robots.txt and refuses "
    "private addresses. Only reports what is written on the page; never guesses an email.",
    {"id": {"type": "integer"}},
    ["id"],
    category="leads",
)
def enrich_lead(id: int) -> str:  # noqa: A002
    out = leads.enrich(id)
    if not out["ok"]:
        return f"Couldn't enrich lead {id}: {out['reason']}."
    return f"Email: {out['email'] or 'none written on the page'}. Contact page: {out['contact_page'] or 'none found'}."


@tool(
    "export_leads",
    "Save the leads as a CSV file the user can open in Excel. Returns the file path.",
    {"min_score": {"type": "integer"}},
    category="leads",
    mutates=True,
)
def export_leads(min_score: int = 0) -> str:
    return f"Saved: {leads.export_csv(min_score=min_score)}"
