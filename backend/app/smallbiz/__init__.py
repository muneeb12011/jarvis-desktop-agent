"""
Small-business office work (SMALL-BUSINESS.md): the jobs that eat hours every week in a shop or small office.

    bank.py       bank statement reconciliation: read any bank's statement (PDF/Excel/CSV), match money in to unpaid
                  invoices in the sales book, sort money out into expense categories (learns from corrections),
                  check the running balance, and write one workbook
    payroll.py    payroll from attendance: biometric punch logs, P/A/L grids or summary sheets -> absents, lates,
                  overtime, advances, optional income tax -> salary sheet, PDF payslips and a bank transfer list
    whatsapp.py   WhatsApp Web customer replies in Zuvo's own Chrome window: read unread chats with each customer's
                  history from the sales book, send replies the user approved, checked against the open chat

Every number is computed in code. Nothing here sends money or files anything with the government.
"""

from __future__ import annotations

from pathlib import Path

from .. import config


def data_dir() -> Path:
    d = Path(config.DATA_DIR) / "smallbiz"
    d.mkdir(parents=True, exist_ok=True)
    return d
