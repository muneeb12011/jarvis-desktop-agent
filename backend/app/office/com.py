"""
Microsoft Office through COM, when it is installed (OFFICE-SALES.md).

Used only where Office does something better than the native libraries: an exact PDF of a Word or Excel file,
recalculating a workbook's formulas, and Outlook mail (reading orders from the inbox, saving drafts). Each call runs
in its own hidden Office instance (DispatchEx), so the person's open Excel or Word windows are never touched, and
alerts are off so no dialog can hang Zuvo. Every function returns '' / [] when Office isn't there.
"""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from pathlib import Path

from ..platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)
_checked: dict[str, bool] = {}


def has(app: str) -> bool:
    """Is this Office app registered on the PC ('Excel.Application', 'Word.Application', 'Outlook.Application')?"""
    if not IS_WINDOWS:
        return False
    if app not in _checked:
        try:
            import winreg

            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, app))
            _checked[app] = True
        except Exception:
            _checked[app] = False
    return _checked[app]


def office_ok() -> bool:
    return has("Word.Application") or has("Excel.Application")


@contextmanager
def _com():
    import pythoncom

    pythoncom.CoInitialize()
    try:
        yield
    finally:
        pythoncom.CoUninitialize()


def export_pdf(src: Path, out: Path) -> str:
    """Exact PDF through Word or Excel. Returns how it was made, or '' when Office couldn't."""
    if not IS_WINDOWS:
        return ""
    ext = src.suffix.lower()
    try:
        import win32com.client as wc
    except Exception:
        return ""
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with _com():
            if ext in (".docx", ".doc", ".rtf") and has("Word.Application"):
                word = wc.DispatchEx("Word.Application")
                word.Visible = False
                word.DisplayAlerts = 0
                try:
                    doc = word.Documents.Open(str(src.resolve()), ReadOnly=True, AddToRecentFiles=False)
                    doc.ExportAsFixedFormat(str(out.resolve()), 17)  # wdExportFormatPDF
                    doc.Close(False)
                finally:
                    word.Quit()
                return "Microsoft Word"
            if ext in (".xlsx", ".xlsm", ".xls") and has("Excel.Application"):
                xl = wc.DispatchEx("Excel.Application")
                xl.Visible = False
                xl.DisplayAlerts = False
                try:
                    wb = xl.Workbooks.Open(str(src.resolve()), ReadOnly=True, AddToMru=False)
                    wb.ExportAsFixedFormat(0, str(out.resolve()))  # xlTypePDF
                    wb.Close(False)
                finally:
                    xl.Quit()
                return "Microsoft Excel"
    except Exception as e:  # noqa: BLE001
        logger.info("Office PDF export failed, using Zuvo's layout: %s", e)
    return ""


def recalc(path: Path) -> bool:
    """Open the workbook in a hidden Excel, recalculate and save, so formula results are stored in the file."""
    if not has("Excel.Application"):
        return False
    try:
        import win32com.client as wc

        with _com():
            xl = wc.DispatchEx("Excel.Application")
            xl.Visible = False
            xl.DisplayAlerts = False
            try:
                wb = xl.Workbooks.Open(str(path.resolve()))
                xl.CalculateFull()
                wb.Save()
                wb.Close(False)
            finally:
                xl.Quit()
        return True
    except Exception as e:  # noqa: BLE001
        logger.info("Excel recalculation failed: %s", e)
        return False


# ------------------------------------------------------------------ Outlook


def outlook_messages(query: str = "", days: int = 3, limit: int = 20, attach_dir: Path | None = None) -> list[dict]:
    """Recent Inbox mail matching words in the subject, sender or body ('from:ali subject:order' or plain words).
    Attachments (PDF, Excel, CSV, Word) are saved to attach_dir. Read-only: nothing is marked or moved."""
    if not has("Outlook.Application"):
        return []
    import datetime as dt

    import win32com.client as wc

    want_from = re.findall(r"from:(\S+)", query or "", re.I)
    want_subject = re.findall(r"subject:(\S+)", query or "", re.I)
    words = [w for w in re.sub(r"(from|subject):\S+", "", query or "", flags=re.I).split() if w]
    since = dt.datetime.now() - dt.timedelta(days=max(1, int(days or 3)))
    out: list[dict] = []
    with _com():
        ns = wc.Dispatch("Outlook.Application").GetNamespace("MAPI")
        items = ns.GetDefaultFolder(6).Items  # olFolderInbox
        items.Sort("[ReceivedTime]", True)
        for it in items:
            if len(out) >= limit:
                break
            try:
                if getattr(it, "Class", 0) != 43:  # olMail
                    continue
                received = it.ReceivedTime
                when = dt.datetime(received.year, received.month, received.day, received.hour, received.minute)
                if when < since:
                    break
                sender = f"{it.SenderName} <{getattr(it, 'SenderEmailAddress', '')}>"
                subject = str(it.Subject or "")
                body = str(it.Body or "")
                hay = f"{sender} {subject} {body}".lower()
                if want_from and not all(f.lower() in sender.lower() for f in want_from):
                    continue
                if want_subject and not all(s.lower() in subject.lower() for s in want_subject):
                    continue
                if words and not all(w.lower() in hay for w in words):
                    continue
                files = []
                if attach_dir is not None:
                    for a in it.Attachments:
                        name = str(a.FileName or "")
                        if Path(name).suffix.lower() in (".pdf", ".xlsx", ".xls", ".csv", ".docx", ".txt"):
                            attach_dir.mkdir(parents=True, exist_ok=True)
                            dest = attach_dir / re.sub(r'[<>:"/\\|?*]', "_", name)
                            a.SaveAsFile(str(dest))
                            files.append(str(dest))
                out.append({"from": sender, "subject": subject, "when": when.isoformat(timespec="minutes"),
                            "body": body[:20000], "attachments": files})
            except Exception:
                logger.debug("skipped one Outlook item", exc_info=True)
    return out


def outlook_draft(to: str, subject: str, body: str, attachments: list[str] | None = None) -> str:
    """Save (never send) an Outlook draft. Returns '' on success, else why not."""
    if not has("Outlook.Application"):
        return "Outlook isn't installed on this PC."
    import win32com.client as wc

    with _com():
        mail = wc.Dispatch("Outlook.Application").CreateItem(0)
        mail.To, mail.Subject, mail.Body = to, subject, body
        for a in attachments or []:
            if Path(a).is_file():
                mail.Attachments.Add(str(Path(a).resolve()))
        mail.Save()
    return ""


def outlook_compose(to: list[str], subject: str, body: str, cc: list[str] | None = None,
                    attachments: list[str] | None = None, action: str = "show") -> str:
    """One email through desktop Outlook: show (opens filled, not sent), draft (saved) or send. '' on success."""
    if not has("Outlook.Application"):
        return "Desktop Outlook isn't installed on this PC; use Outlook on the web (via=web)."
    import win32com.client as wc

    try:
        with _com():
            mail = wc.Dispatch("Outlook.Application").CreateItem(0)
            mail.To = "; ".join(to)
            if cc:
                mail.CC = "; ".join(cc)
            mail.Subject, mail.Body = subject, body
            for a in attachments or []:
                mail.Attachments.Add(str(Path(a).resolve()))
            if action == "send":
                mail.Recipients.ResolveAll()
                mail.Send()
            elif action == "draft":
                mail.Save()
            else:
                mail.Display(False)
    except Exception as e:  # noqa: BLE001 - Outlook's own error, in its words
        return f"Outlook refused: {str(e)[:200]}"
    return ""
