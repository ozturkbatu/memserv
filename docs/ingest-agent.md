# Ingest: instructions for the agent

You connect a business's files to memserv. The service never holds drive credentials. You get the files onto
disk (a sync folder, an export, rclone), run the ingest, then work through what it could not decide itself.

## 1. Get real files on disk
Google Docs/Sheets/Slides are not files in a sync folder; export them to docx/xlsx/pptx first. Do not hand the service
shortcut files. OneDrive and Dropbox files are usually fine as they are.

## 2. Run it
    memserv ingest <folder> --dest <store> --prefix <Name> --group-depth 1 --label "<where it lives>"

- `--dest` is always required. Use one prefix per source folder; a prefix belongs to its first source.
- Re-runs are cheap: unchanged files are not opened. Run it as often as you like.
- The report lists `held` (waiting for a decision), `failed` (could not be read; the old note is kept), `skipped`,
  `unresolved` (references to files that do not exist) and `duplicates`. Tell the human about the last two.

## 3. Work through the queue
    memserv review list --dest <store> --prefix <Name>
    memserv review decide --dest <store> --prefix <Name> "<source path>" --action full|card|skip|note [...] --by <you>

Then run the ingest again so decisions take effect. A decision belongs to the file's content: if the file changes, it is
asked about again; if it moves, nothing is asked.

### Long PDF without an ISBN
Look at the file name and the opening text. A published book -> `--action card`, and find its ISBN and summary (below).
A company document (handbook, report, process, contract) -> `--action full`: the text is what you want.

### Possible personal data
The reason says what the file looks like (payslip, CV, bank statement, IBAN, many email addresses). You decide, using
what the document actually is:
- Clearly fine (a company's own invoice template, a list of public business addresses) -> `--action full`.
- Clearly private (a payslip, a CV, a medical letter) -> `--action skip`.
- Unsure -> ask the human, name the file and the reason, and wait. Do not guess. Record their name with `--by`.
Never put personal data into a summary.

### HTML that only works with JavaScript
The service does not run scripts. Open the file, understand what it is, and record a short description:
`--action note --summary "<what it is and what it is for>" --summary-source <the file>`.

### Books: summaries
Books are stored as a card (title, ISBN, contents), not as text. A short summary makes the card useful.
1. `memserv review list` shows `books_without_summary` with the **opening text of each file**.
2. **Check that the opening text matches the book the file name claims.** File names are often wrong (an encyclopedia
   excerpt named like a bestseller was found in testing). If it does not match, do not attach a summary; tell the human.
3. Look the book up by ISBN: Open Library (`openlibrary.org/search.json?isbn=...`, then the work's `description`) has
   descriptions for only some books; fall back to a web search for the title, author and ISBN. Only the ISBN or title
   leaves the machine, never document text.
4. Write 2-4 sentences in your own words. Record the source:
   `--summary "<text>" --summary-source <URL> --by <you>`. If you found the ISBN yourself, add `--isbn`.
   No source, no summary. If you made a mistake, `--clear` removes the decision.
