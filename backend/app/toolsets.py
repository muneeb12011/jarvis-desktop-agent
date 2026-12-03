"""
Dynamic toolsets. Zuvo has 70+ tools once integrations are loaded; sending
every schema on every request wastes tokens, burns free-tier quota faster,
slows small local models to a crawl and makes tool choice worse.

So each request carries the CORE tools plus whichever groups are switched
on. Groups switch on automatically from keywords in your request, or the
model asks for them with the `enable_tools` meta-tool. Integration tools
(MCP servers, HTTP actions, plugins) are grouped by their source.
"""

from __future__ import annotations

import re

from .providers import ToolSpec
from .tools import Tool

CORE = {
    "get_datetime",
    "system_status",
    "open_app",
    "open_url",
    "web_search",
    "read_webpage",
    "weather",
    "play_youtube",
    "news_headlines",
    "daily_briefing",
    "remember",
    "recall",
    "set_reminder",
    "set_timer",
    "list_reminders",
    "media_control",
    "set_volume",
    "run_powershell",
    "screenshot",
    "click_element",
    "click",
    "type_text",
    "press_keys",
    "update_plan",
    "take_note",
    "start_background_job",
    "start_team",
    "run_routine",
}

CORE |= {"update_profile"}
CORE |= {"chrome_tab", "focus_window", "list_windows"}  # follow-ups in the window already open (INTELLIGENCE-2.md)
CORE |= {"alert_phone"}  # Zuvo can always reach the user on their phone
CORE |= {"powershell_help"}  # tiny schema; keeps shell commands right first time
CORE |= {"knowledge_search", "my_direction", "direction_lessons", "open_lesson"}  # what the user's sources said, with source and date (knowstore.py)
CORE |= {"run_skill"}  # skills replay in seconds; the model must always be able to reach them
CORE |= {"unfinished_tasks", "task_note"}  # carry on after a shutdown (CONTINUITY.md)
CORE |= {"diary"}  # what happened on any day, kept for good (DIARY.md)
CORE |= {"phone_away"}  # the phone app from another city, PC on/off (PHONE-AWAY.md)
CORE |= {"about_me", "undo_last", "undo_last_request", "remember_about", "recall_about", "add_commitment", "list_commitments"}

BUILTIN_GROUPS = {
    "files": [
        "list_dir",
        "read_file",
        "write_file",
        "find_files",
        "open_path",
        "make_folder",
        "copy_path",
        "move_path",
        "rename_path",
        "organize_folder",
        "download_file",
        "search_documents",
    ],
    "windows": ["list_windows", "focus_window", "window_action", "close_app", "power", "set_brightness"],
    "screen_extra": ["scroll", "drag", "wait", "save_screenshot"],
    "clipboard": ["clipboard_read", "clipboard_write", "clipboard_history", "clipboard_restore"],
    "memory_extra": ["forget", "cancel_reminder", "list_notes", "list_lessons", "forget_lesson"],
    "assistant": [
        "jarvis_settings",
        "integrations_status",
        "reload_integrations",
        "list_jobs",
        "job_result",
        "cancel_job",
        "pause_job",
        "resume_job",
        "stop_all_jobs",
        "team_status",
        "cancel_team",
        "undo_history",
    ],
    "agents": ["ai_agents_overview", "ai_agent_detail", "ai_agent_control"],
    "routines": ["create_routine", "list_routines", "delete_routine", "toggle_routine"],
    "data": ["backup_now", "list_backups", "restore_backup", "export_my_data", "make_support_report"],
    "activity": ["activity_report", "activity_search", "what_was_i_doing"],
    "workspaces": ["save_workspace", "restore_workspace", "list_workspaces", "delete_workspace"],
    "people": ["complete_commitment", "list_people", "forget_about"],
    "headsup": ["headsup", "recent_headsups", "read_window_text"],
    "leads": [
        "application_kit",
        "save_application_item",
        "attach_file",
        "people_on_page",
        "open_chat_with",
        "set_lead_profile",
        "find_leads",
        "list_leads",
        "lead_detail",
        "draft_outreach",
        "update_lead",
        "add_lead",
        "enrich_lead",
        "export_leads",
        "plan_comments",
        "read_feed",
        "save_screen_leads",
        "save_comments",
        "show_comment_drafts",
        "approve_comments",
        "next_comment",
        "post_approved_comment",
        "finish_comment",
        "skip_comment",
        "comment_report",
    ],
    "skills": ["start_recording", "stop_recording", "save_last_task_as_skill", "list_skills", "delete_skill"],
    "screen_recall": ["screen_recall_search", "screen_recall_at"],
    "security": ["security_check", "verify_action_log", "lock_jarvis"],
    "proof": ["rehearse_web_form", "list_proofs"],
    "intel": ["watch_feed", "watch_page", "list_watches", "unwatch", "recent_intel_events"],
    "knowledge": ["research_topic", "research_result", "save_fact", "direction_task"],
    "office": ["excel_build", "word_build", "pdf_build", "word_fill_template", "mail_merge", "pdf_tools",
               "make_sales_document", "business_profile", "outlook_email", "outlook_inbox"],
    "sales": ["intake", "show_batch", "scan_app_form", "save_app_form", "teach_app", "enter_batch", "list_entry_apps",
              "sales_report", "run_sales_job", "run_playbook", "find_business_contacts", "read_app", "crm_push",
              "sales_book", "record_payment", "deal", "schedule_sales"],
    "smallbiz": ["bank_reconcile", "bank_apply", "expense_rule", "staff", "payroll_rules", "run_payroll",
                 "close_payroll", "whatsapp_inbox", "whatsapp_send", "whatsapp_drafts", "autopilot"],
    "workpack": ["export_workpack", "import_workpack"],
    "reverse": ["re_inspect", "re_strings", "re_data", "re_unpack", "re_api"],
    "meeting": [
        "start_meeting",
        "stop_meeting",
        "meeting_status",
        "meeting_notes",
        "list_meetings",
        "track_meeting_actions",
    ],
}
_NAME_TO_GROUP = {name: g for g, names in BUILTIN_GROUPS.items() for name in names}

GROUP_HELP = {
    "office": "make finished Excel workbooks (formats, totals, summaries, charts), Word documents and PDFs in one call, fill Word templates and mail merge, convert/merge/split/read PDFs and fill PDF forms, invoices and quotations with exact totals, the company's business profile",
    "sales": "sales office work end to end: read orders/leads from email (Outlook, Gmail), PDFs, sheets and text into a batch, learn the company's own entry program once and type records into it with read-back, sales reports, whole jobs and saved playbooks, read an app window as text, find businesses' published emails and phones in the background",
    "smallbiz": "small business office work: reconcile a bank statement against invoices and sort expenses, payroll from attendance (biometric/sheet) with salary sheet, payslips and bank transfer list, staff list, read unread WhatsApp Web customer chats, drafted replies and send the ones the user approved, the autopilot that does all this by itself",
    "workpack": "save learned skills, entry programs and playbooks as one shareable .zuvopack file, or load one",
    "reverse": "reverse engineering: what a program/.exe/.dll or app folder is built with and what it does, the hidden text, SQL and connection strings in it, where an app keeps its data and reading its databases (SQLite, FoxPro .dbf, Access) and settings read-only, taking apart Electron/PyInstaller/.NET/zip/installer files, and mapping a website's hidden API while the user uses it",
    "knowledge": "research a question in the background with cited sources, read research results, keep a fact from a page with its link",
    "intel": "watch RSS/Atom feeds and web pages (docs, changelogs, prices) in the background, list/stop watches, "
    "and read recent events from watched sources (GitHub, feeds, pages)",
    "bgweb": "background mode: open, read, click and type on web pages in Zuvo's own Chrome window without the user's mouse or keyboard",
    "proof": "rehearse a web form in a throwaway browser (nothing is sent until the user approves the proof card), list proof cards waiting for approval",
    "security": "security self-test, check the tamper-evident action log, lock Zuvo so nothing can change",
    "code": "understand and work on the user's own code projects: index a project folder, overview, map of a big repo and its areas, search the source, find where a function is defined and used, outline a file, read numbered lines, make exact edits (diff, approval, undo), open in VS Code, start a new project",
    "git": "git for the user's projects: status, diff, log, commit, make/switch/delete branches, pull and push (those always ask), init",
    "data_entry": "data entry work: read rows from Excel/CSV/PDF/pasted text, check records (missing fields, bad emails/phones/dates/amounts, duplicates), add rows to a CSV or Excel file with read-back, fill an on-screen form field by field with read-back",
    "files": "browse, read (incl. PDF/Word/Excel/PowerPoint), search inside documents, write, find, open, copy, move, rename, tidy and download files and folders",
    "windows": "list/focus/minimize/close windows and apps, brightness, lock/sleep/shutdown",
    "screen_extra": "scroll, drag, wait for UI, save a screenshot to disk",
    "clipboard": "read or set the clipboard, see what was copied earlier today and put an old clip back",
    "memory_extra": "forget facts, cancel reminders, list notes, see and delete what you've learned about how the user likes things",
    "data": "backups of the user's Zuvo data, restore, download my data, a support report to share",
    "assistant": "Zuvo's own settings, integrations status/reload, background job list/detail/pause/resume/cancel",
    "agents": "see which other AI tools are running (Claude Code, Cursor, Codex...), what each is doing, which one needs the user, and nudge one",
    "routines": "create/list/delete automations that run on a schedule or when something happens",
    "activity": "the user's computer activity history: time spent per app, what they were doing when",
    "workspaces": "save and restore window layouts (e.g. a 'coding' setup)",
    "people": "mark promises done, list or forget known people and projects",
    "headsup": "screen-aware help on/off/mute, what it last pointed out, read a window's text (terminal output)",
    "leads": "find clients and leads from public job boards and 'who is hiring' posts, score them, save them, write outreach drafts (never sends), export to CSV, and comment on many posts at once (plan, write, approve, post)",
    "skills": "learn a task by watching the user do it once ('watch me'), save the task you just did as a skill, list or delete skills",
    "screen_recall": "search the text the user had on screen earlier (prices, errors, messages, pages they saw), or what was on screen at a time",
    "meeting": "record/transcribe a call or meeting, its summary and action items, past meeting notes",
}

# Cheap keyword routing so common requests don't need an extra round trip.
_KEYWORDS: list[tuple[str, str]] = [
    (r"\b(reverse[- ]?engineer\w*|decompil\w*|disassembl\w*|unpack|asar|pyinstaller|ilspy|\.exe|\.dll|exe file|dll|binary|binaries|file format|what('s| is) inside|how (does|is) (this|that|the) (app|program|software|site|website) (work|built|made)|where does .{0,30} (keep|store|save)|its (database|data file)|\.dbf|foxpro|\.mdb|\.accdb|sqlite|hidden api|api (calls|endpoints|map)|endpoints?|network (calls|requests|traffic))\b", "reverse"),
    (r"\b(bank statement|statement|reconcil\w*|expenses?|spend(ing)?|spent|bank charges|payroll|salar(y|ies)|payslips?|pay ?slips?|attendance|biometric|punch(es)?|overtime|advances?|staff|employees?|wages|whats ?app|customers? (messages?|chats?)|reply to (customers|my customers|messages)|unread|drafts?|autopilot|by itself|automatic(ally)?)\b", "smallbiz"),
    (r"\b(share|export|import|pack|zuvopack|another (pc|computer)|colleague|new pc|move (my|the) (skills|workflows?))\b", "workpack"),
    (r"\b(direction|my plan|what should i (do|learn|study)|career|stuck|research\w*|find out (about|what|whether|if|how)|look (in)?to|dig into|sources?|cite|citations?|keep (this|that) fact|save (this|that) fact)\b", "knowledge"),
    (r"\b(rss|atom|feeds?|watch (this|that|the)( \w+)? (page|site|feed|blog|docs?)|monitor (this|that|the|a)|"
     r"keep an eye on|tell me (when|if) .{0,40}(changes?|posts?|publish|in stock)|changelog|watch(es|ing)? list|"
     r"what('?s| is) new (on|in|from)|events?|alerts?|notifications?)\b", "intel"),
    (r"\b(web ?form|contact form|sign ?up form|submit (the|this|a) form|fill (in |out )?(the |this |a )?(web|online|contact|sign ?up|order|booking|registration) ?form|rehears\w*|dry ?run|proofs?|receipts?)\b", "proof"),
    (r"\b(security|secure|lock (yourself|zuvo|jarvis|down)|lockdown|action log|audit|hacked|stolen)\b", "security"),
    (
        r"\b(data ?entry|enter (the|these|this|them|all|each|every)|fill (in |out )?(the |this |these |a )?(form|forms|sheet|spreadsheet)|"
        r"form filling|add (these|them|the rows?|rows?) to|rows?|records?|spreadsheet|excel|xlsx|csv|"
        r"check (the|this|these|my) (data|sheet|list|records)|duplicates?|invoices?|typ(e|ing) (it|them|this) (in|into))\b",
        "data_entry",
    ),
    (
        r"\b(excel|xlsx|spreadsheet|workbook|sheet|word (doc|file|document)|docx|pdf|invoices?|quotations?|quotes?|"
        r"receipts?|delivery notes?|letterhead|template|mail ?merge|report|chart|pivot|summary sheet|my company|business profile|outlook)\b",
        "office",
    ),
    (
        r"\b(orders?|sales|leads?|customers?|clients?|entries|entry|data ?entry|enter (them|these|the|all|each|this)|"
        r"erp|crm|hubspot|zoho|salesforce|pipedrive|odoo|software|our (system|program|app)|company (system|program|app|software)|batch|playbook|daily orders|"
        r"outlook|inbox|emails? (from|of)|contacts? (of|for)|emails? of|phone numbers?|maps|google maps|businesses|shops|"
        r"learn (this|the) form|watch me enter|owes?|owed|overdue|unpaid|paid|payments?|deals?|pipeline|follow ?ups?|"
        r"quotes? (sent|status)|deal (won|lost)|prospects?|sold|sell|sales briefing)\b",
        "sales",
    ),
    (
        r"\b(file|folder|pdf|docx?|xlsx?|pptx?|excel|spreadsheet|word doc|powerpoint|slides?|invoice|contract|resume|cv|download|desktop|documents?|mentions?|read the|save (it|this) (to|as)|csv|move|copy|rename|"
        r"organi[sz]e|tidy|declutter|sort (my|the))\b",
        "files",
    ),
    (
        r"\b(codebase|code ?base|repo|repository|source code|my code|the code|project folder|function|class|method|refactor|"
        r"bug|stack ?trace|implement|endpoint|module|import|unit tests?|vs ?code|vscode|visual studio code|my editor|new project|scaffold|"
        r"developer mode|dev mode|\w+\.(py|ts|tsx|js|jsx|go|rs|java|cs|cpp|php|rb|kt))\b",
        "code",
    ),
    (
        r"\b(git|commit|commits|committed|push|pull|branch|branches|merge|stash|diff|staged|unstaged|uncommitted|"
        r"github|gitlab|repo status|what changed|changes in (my|the) (code|project|repo))\b",
        "git",
    ),
    (r"\b(window|minimi[sz]e|maximi[sz]e|close|lock|shut ?down|restart|sleep|brightness|switch to)\b", "windows"),
    (
        r"\b(ai (agents?|tools?|assistants?)|agents?|claude code|codex|cursor|windsurf|copilot|gemini cli|aider|antigravity|"
        r"chatgpt|is (it|that|claude|cursor|codex) (stuck|waiting|done|finished|working)|what('?s| is| are) .{0,25}doing|"
        r"needs? me|waiting for me)\b",
        "agents",
    ),
    (r"\b(clipboard|copied|copy|paste|pasted)\b", "clipboard"),
    (
        r"\b(forget|cancel|notes?|what (have|did) you (learn|learned)|my rules|why did you do (it|that) that way)\b",
        "memory_extra",
    ),
    (r"\b(save (location|folder)s?|where (do|will|did) you save|save (my |the )?(files|downloads|screenshots|notes) (to|in))\b", "assistant"),
    (r"\b(setting|voice|speak (faster|slower)|integration|plugin|background|jobs?|teams?|parallel)\b", "assistant"),
    (r"\b(back ?ups?|backed up|restore|my data|export (all|everything)|support report|erase (my|all)|"
     r"lost my (memories|data))\b", "data"),
    (
        r"\b(routine|automat|every (day|morning|evening|week|hour|monday|weekday)|whenever|when i open|"
        r"each time|schedule)\b",
        "routines",
    ),
    (
        r"\b(what was i|how long|time spent|spent .* (on|in)|yesterday|earlier today|this morning|"
        r"productiv|activity|history)\b",
        "activity",
    ),
    (
        r"\b(leads?|prospects?|clients?|customers?|outreach|who.s hiring|who is hiring|find me (work|gigs?)|freelance (work|gigs?))\b",
        "leads",
    ),
    (r"\b(workspace|layout|setup|arrange)\b", "workspaces"),
    (r"\b(done with|finished|completed|delivered|who do i know|people|projects|forget|don.t know)\b", "people"),
    (
        r"\b(heads.?up|errors?|terminal|traceback|what was that|that last|watch my|point(ing)? out|"
        r"read (the |my )?(window|terminal|output))\b",
        "headsup",
    ),
    (r"\b(meeting|call|standup|stand-up|minutes|transcri\w*|take notes|action items)\b", "meeting"),
    (r"\b(scroll|drag|wait for)\b", "screen_extra"),
    (
        r"\b(skills?|watch me|let me show you|show you how|learn (how|this)|record (this|me|what i do)|save (that|this|it) as|"
        r"remember how (you|to)|stop (watching|recording)|shortcut for (this|that))\b",
        "skills",
    ),
    (
        r"\b(i saw|i was reading|on (my|the) screen|did i see|i had open|was showing|seen earlier|saw (it|that|a|an|the)|"
        r"screen recall|what did (it|that|the)( \w+)? (say|show)|the (price|number|error|message|link|address) (i|that))\b",
        "screen_recall",
    ),
    # Social sites and "comment on posts": the batch-comment tools, scrolling, and reading page text without vision.
    (r"\b(facebook|fb|instagram|insta|linkedin|twitter|reddit|feed|comment(s|ing)? on|posts?)\b", "leads"),
    (r"\b(connections?|recruiters?|founders?|outreach|my network|hiring managers?)\b", "leads"),
    (r"\b(cv|resumes?|résumé|portfolio|apply(ing)? (for|to|on)|applications?|easy apply|upload (my|the|a) (file|cv|resume)|clients?|freelanc\w*|gigs?|proposals?|jobs?)\b", "leads"),
    (r"\b(facebook|fb|instagram|insta|linkedin|twitter|reddit|feed|posts?|comment(s|ing)? on)\b", "screen_extra"),
    (r"\b(facebook|fb|instagram|insta|linkedin|twitter|reddit|feed|posts?|comment(s|ing)? on)\b", "headsup"),
    (
        r"(https?://|www\.|\.com\b|\.org\b|\.io\b|website|web ?page|browser|tab|log ?in|sign ?in|form|"
        r"checkout|github|gmail|youtube\.com)",
        "mcp:browser",
    ),
]


def group_of(tool: Tool) -> str:
    if tool.name in CORE:
        return "core"
    if tool.source != "builtin":
        return tool.source
    return _NAME_TO_GROUP.get(tool.name, tool.category)


def available_groups(tools: dict[str, Tool], allow_gui: bool = True) -> dict[str, list[Tool]]:
    groups: dict[str, list[Tool]] = {}
    for t in tools.values():
        if not allow_gui and t.ui_thread:
            continue
        g = group_of(t)
        if g != "core":
            groups.setdefault(g, []).append(t)
    return groups


def keyword_groups(text: str, known: set[str]) -> set[str]:
    low = text.lower()
    hits = {g for pattern, g in _KEYWORDS if re.search(pattern, low)}
    from . import connectors  # Connections (Gmail, Slack, Notion...) route by their own keywords

    hits |= connectors.keyword_hits(low)
    from . import background

    if background.on():  # five small tools; web work goes to Zuvo's own Chrome window while this is on
        hits.add("bgweb")
    # Mentioning an integration by name switches it on ("ask github...", "home assistant").
    for g in known:
        if ":" in g:
            name = g.split(":", 1)[1].replace("_", " ")
            if name and re.search(rf"\b{re.escape(name)}\b", low):  # whole words: "x" must not match "next"
                hits.add(g)
    return hits & known


def meta_spec(groups: dict[str, list[Tool]], enabled: set[str]) -> ToolSpec | None:
    off = {g: ts for g, ts in groups.items() if g not in enabled}
    if not off:
        return None
    lines = []
    for g, ts in sorted(off.items()):
        if g in GROUP_HELP:
            desc = GROUP_HELP[g]
        else:
            first = ts[0].description.split("] ", 1)[-1].split(".")[0][:90]
            desc = f"{len(ts)} tools from the {g} integration, e.g. {first}"
        lines.append(f"- {g}: {desc}")
    return ToolSpec(
        "enable_tools",
        "Load more abilities before using them. Call this whenever the task needs a capability you don't "
        "currently have a tool for. Available groups:\n" + "\n".join(lines),
        {
            "type": "object",
            "properties": {"groups": {"type": "array", "items": {"type": "string", "enum": sorted(off)}}},
            "required": ["groups"],
        },
    )


def select(tools: dict[str, Tool], enabled: set[str], allow_gui: bool = True, threshold: int = 36) -> list[ToolSpec]:
    usable = {n: t for n, t in tools.items() if allow_gui or not t.ui_thread}
    if len(usable) <= threshold:
        return [t.spec() for t in usable.values()]
    specs = [t.spec() for t in usable.values() if group_of(t) == "core" or group_of(t) in enabled]
    meta = meta_spec(available_groups(usable, allow_gui), enabled)
    if meta:
        specs.append(meta)
    return specs
