# Small-business office work

Three jobs that eat hours every week in a shop or small office. Every number is computed in code (no AI arithmetic).
Nothing here pays anyone, files anything with FBR, or sends a message without your OK.

## Bank statement reconciliation
Say: "reconcile my bank statement" and give the file (PDF, Excel or CSV from HBL, Meezan, UBL, MCB, Alfalah, any bank).

- **Money in** is matched to unpaid invoices in the sales book. It is *sure* when the invoice number is in the
  narration, or when the customer is named and the amount equals what they owe. It is *likely* when only the amount
  matches, or when the name matches a smaller amount (a part payment).
- **Money out** is sorted into categories: electricity (K-Electric, LESCO...), gas, internet and phone, salaries,
  rent, taxes, fuel, bank charges and more. When you say what an unsorted payment was, Zuvo remembers it (`expense_rule`).
- The running balance is checked on every row, and repeated rows are flagged.
- You get one workbook with these sheets: Summary, Transactions, Matched payments, Money in not matched, Expenses,
  By month and Problems.
- Payments go into the sales book only after you agree (`bank_apply`: only the sure matches, or the rows you name).

## Payroll from attendance
1. Add your staff once: "add Ali Raza, machine ID 1, salary 60,000, Meezan PK..." Or import a sheet with Name and
   Salary columns. Advances can have a monthly installment.
2. Set your office rules once (`payroll_rules`):
   - timing 9 to 6, with a 15 minute grace
   - 3 lates = 1 day cut
   - one day's pay = salary / 30, 26 or the days in the month
   - Sunday off, plus your holidays
   - paid leaves
   - overtime rate
   - optional salaried income tax from an editable FY2025-26 slab table (check FBR's slabs each July)
   - EOBI
3. Say "make November payroll" with the attendance file. Zuvo reads three kinds of file:
   - a biometric machine export (ZKTeco etc.)
   - a P/A/L day grid
   - a summary sheet

You get a salary sheet workbook (salary sheet, daily attendance, bank transfer list, things to check), one PDF with
every payslip, and a bank transfer CSV. Days the export doesn't cover aren't counted as absent. Advance balances are
reduced only when you say the payroll is final (`close_payroll`).

## WhatsApp customer replies
WhatsApp Web runs in Zuvo's own Chrome window, in a tab of its own. The first time, say "show your Chrome window",
then scan the QR code from your phone (WhatsApp > Linked devices).

- "Reply to my WhatsApp customers": Zuvo reads the unread chats. For each customer it also looks up what the sales
  book knows: what they owe, their recent orders and quotes, and any deal in progress. Then it writes each person a
  reply about what they asked.
- Every send asks you first and shows the chat and the exact text. Before typing, the code checks four things:
  - the open chat is the right person
  - the reply isn't a canned line
  - the same text was never sent to this chat before
  - a long text already sent to someone else isn't reused
- After sending, Zuvo reads the last bubble back to confirm the message went out.

Data is kept in `DATA_DIR/smallbiz/`: expense_rules.json, staff.json, payroll_rules.json, recon/, payroll/ and wa_sent.json.

## Autopilot: it runs by itself, and only problems reach you
The autopilot is on by default and watches Downloads (`autopilot` tool: folders, on/off, quiet hours).
- **New bank statement:** reconciled the moment it lands. Payments that match an invoice for sure are recorded.
- **New attendance export:** becomes this month's draft payroll.
- **WhatsApp** (turn on once with "draft my WhatsApp replies automatically"): every 10 minutes, unread customers get a
  reply drafted from their own messages and history. Complaints, delays and refunds come to you as urgent alerts.
  "Show WhatsApp drafts", then "send them", asks you once for all of them.
- **Alerts only when needed:** an alert reaches you (HUD and phone) when something needs a person: money that matches
  no invoice, a balance that doesn't add up, a repeated charge, payroll items to check, or a job that failed. A clean
  run stays quiet and only appears in the log.

## Carry on after a shutdown
Any real task (several steps, or anything that changes something) is written down as it runs: your words, each step
done, and the batches, files and chats involved. If Zuvo closes, the PC shuts down or sleeps, or the task stops on an
error, the task stays open. At the next start you get one alert. Say "continue" and Zuvo picks up at the right step
without redoing anything that was already sent or entered. Stored in DATA_DIR/continuity.json.

## Share a learned workflow
"Export my workflows" saves your skills (taught by showing), learned company programs and playbooks as one
`.zuvopack` file. "Import work pack <file>" on another PC shows what's inside, then adds it after you say yes.

What stays out of the file:
- passwords
- customers, invoices, staff and chats
- playbook email addresses, unless you ask

The file is checksummed. Imported playbooks are never pre-approved.

Note: steps where you typed text in a recorded skill keep that text. Check a skill before you share it.
