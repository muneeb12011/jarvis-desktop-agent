# Office & sales automation

For people who take orders and leads, type them into their company's software, and send out Excel, Word and PDF
files.

## What you can say

- "Read today's order emails in Outlook and put them in a batch." This uses **intake**: email (Outlook or Gmail), PDFs, Excel or CSV files, a folder, or pasted text. Values are never invented; anything not found in the source is left empty and listed.
- "Learn this form as SalesPro." This uses **scan_app_form / save_app_form**: Zuvo reads the open entry form through UIA and saves an entry template. For tricky apps, say "let me show you once" (**teach_app**) and do one record yourself.
- "Enter batch b1201-xxxxx into SalesPro." This uses **enter_batch**. You get one approval card for the whole batch. Zuvo reads every field back before pressing Save, catches error pop-ups, waits for the success text, never enters a row twice, and stops at the first problem with "start_row=N" to resume.
- "Make a sales report by customer as Excel and PDF." This uses **sales_report**. The Excel file gets a summary sheet with live formulas and a chart. The headline numbers are computed in code, not by the model.
- "Make an invoice / quotation / receipt / delivery note for Ali Traders." This uses **make_sales_document**. Totals use exact decimal maths, numbers run INV-0001, QT-0001 and so on, and the letterhead comes from your business profile.
- **excel_build, word_build, pdf_build, word_fill_template, mail_merge** and **pdf_tools** (convert, merge, split, text, tables, form fill) build native files with openpyxl, python-docx and reportlab. Microsoft Office (COM) is used for conversion when it's installed.
- "Every morning: read order emails, enter them into SalesPro, build the report, draft the email to my manager. Save that as daily orders." This uses **run_sales_job** with save_as. After that, "run daily orders" repeats the whole job with no model thinking. You still approve the entry step, and the email is only saved as an Outlook draft.
- "Find contacts for bakeries in Lahore." This uses **find_business_contacts** and runs as a background job with no browser window. The business list comes from the Google Places API key (Settings), a Maps list on screen, or a sheet. Zuvo fetches each business's own website (home, contact and about pages), respects robots.txt, and skips sites that block or show a captcha, listing them. It never guesses an address. The results go to a batch and an Excel file.

## Outlook (one step, no clicking)

- "Email Rita the quote" uses **outlook_email**. On desktop Outlook, Zuvo fills the email through Outlook itself: show opens it filled in, draft saves it, and send sends it after your approval card. On Outlook on the web, it opens a new email in Chrome with To, Subject and Body already filled, and sending is one click on Send.
- **outlook_inbox** reads desktop Outlook mail without the screen.
- Typing an address and pressing Enter in the To box no longer counts as "sent". Before, this wrongly blocked the real email later as a duplicate.

## CRM

- "Put these leads in HubSpot" uses **crm_push**. HubSpot is connected under Settings > Connections. Contacts are added or updated by email, so nothing is ever duplicated. Rows without an email become companies. With deals, each order also gets a deal linked to its contact. Every row gets a CRM note.
- For Zoho, Salesforce, Pipedrive or Odoo, crm_push writes an import-ready CSV with that CRM's own column names. A CRM that is a desktop program goes through enter_batch like any company software.
- A saved sales job can include the CRM step: run_sales_job with crm=hubspot (and crm_deals).

## Small and big sales (the sales book)

- Every invoice, receipt, order confirmation and quotation Zuvo makes is written into the sales book (`backend/app/sales/book.py`, `DATA_DIR/sales/book.json`) with its total and due date. The due date comes from your payment terms, for example "Net 15".
- Small sales: "Sold 5 boxes to Ali at 500, cash" makes a receipt that counts as a paid sale. "Who owes me?" uses **sales_book** overdue, which lists each customer's email so Zuvo can write personal reminders as drafts. "Ali paid 2000" uses **record_payment**, which pays off the oldest invoices first. "How were sales this month?" uses **sales_book** summary.
- Big sales: **deal** moves each deal through lead, contacted, meeting, quoted, negotiating, then won or lost. Each deal has a next step and a date. A quotation moves its customer's deal to quoted, with a follow-up in 5 days. An invoice marks the deal won. "Follow-ups due" lists who to contact today. "Pipeline" shows the value at each stage, the likely value and the win rate.
- Leads from the contact finder go into the pipeline with crm_push crm=pipeline.
- "Give me my sales briefing" combines sales today and this month, money owed, overdue invoices, follow-ups and the pipeline. "Make the sales book an Excel" builds one workbook.
- Hands-free: **schedule_sales** runs a saved job, or the briefing, at a set time, for example on weekdays at 09:00. A job that types into your software or the CRM asks you once when you schedule it, then runs by itself. Every record is still read back before Save, and emails stay drafts. If you change the job, it asks again.

## Settings > Office & sales

These are the speed settings (see SPEED-ENGINE.md), your business profile (company, address, tax %, currency, prefixes, bank,
logo, signature), the Places key (kept in the key vault), and your saved entry apps and sales jobs, each with Run and Delete.

## Files

- `backend/app/office/`: `excel.py`, `word.py`, `pdf.py`, `com.py` (Office and Outlook), `business.py`, `sales_docs.py`.
- `backend/app/sales/`: `intake.py`, `batches.py` (`DATA_DIR/sales/batches`), `appdrive.py` (entry templates, `DATA_DIR/sales/apps.json`), `report.py`, `playbooks.py`, `contacts.py`.
- Tools: `backend/app/tools/office_tools.py`, `backend/app/tools/sales_tools.py`. Toolsets are `office` and `sales`, picked by keywords.
- Remote control later: `backend/app/remote_hook.py` is the single door a future relay will use. It reuses every approval and has no server.

Tests: `backend/tests/test_office_sales.py`.
