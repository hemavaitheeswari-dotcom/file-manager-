# Smart File Organizer (Advanced)

A Python desktop application to organize files by type, date, and custom rules; monitor folders; detect duplicate files; undo organizer moves; and load custom Python plugins.

## Setup in VS Code

Requires Python 3.9+ (tkinter is included with the standard Windows/macOS installers).

1. Extract the ZIP and open the `smart_file_organizer` folder in VS Code.
2. Open Terminal → New Terminal.
3. Create a virtual environment:

**Windows PowerShell**
```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
```

**macOS / Linux**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

4. Install optional libraries:
```bash
python -m pip install -r requirements.txt
```
5. Edit `config.json`: set `source_dir` to a test folder you created. Set `destination_dir` to another folder, or leave it empty to organize inside the source folder.
6. Run the GUI:
```bash
python organizer.py
```

Keep **Dry-run** checked first. Review the preview before unchecking it and moving files.

## Included features

- Tkinter desktop GUI with folder pickers and live activity log
- Start Organizing, Start Watch, Stop Watch, Dry-run, Find Duplicates, Undo Moves
- Ten file categories: Images, Documents, PDFs, Spreadsheets, Presentations, Videos, Audio, Archives, Code, Executables, plus Others
- Date, type, and type-plus-date organization
- JSON custom rules and conflict handling
- Duplicate detection using file size and SHA-256
- Confirmation before sending extra duplicate copies to Recycle Bin / Trash (requires Send2Trash)
- Undo journal for organizer moves
- Image EXIF capture dates (Pillow) and PDF creation metadata (PyMuPDF), with modified-date fallback
- Optional PDF text keyword matching in JSON custom rules
- Desktop move notifications when Plyer and the desktop environment support them
- Drop-in Python plugins in `rules/`

## Ignored files

`ignore_patterns` in `config.json` (default: `*.crdownload`, `*.part`, `*.tmp`, ...) skips half-downloaded files.

## Custom JSON rules

Rules are evaluated in order before general sorting. Example:
```json
{
  "match": {"extension": [".pdf"], "pdf_text_contains": "invoice"},
  "destination": "Important/Invoices/{year}/{month}"
}
```
Available match fields include `extension`, `name_contains`, and `pdf_text_contains` (the latter searches extractable PDF text). Available placeholders: `{year}`, `{month}`, `{month_name}`, `{category}`.

## Python plugin rules

Add a `.py` file to `rules/`. It must provide:
```python
def classify(path):
    if path.suffix.lower() == ".log":
        return "Log_Files"
    return None
```
Return a destination folder name, or `None` to let the next rule classify the file. Restart the app to load plugins. **Only use plugin code you trust; Python plugins execute on your computer.**

## CLI mode

```bash
python organizer.py --cli --dry-run
python organizer.py --cli
python organizer.py --cli --source "D:/Test" --by type_date --dry-run
```

## Scheduling / startup

Use your operating system's scheduler to run the CLI command.

**Windows Task Scheduler:** Create Basic Task → choose a trigger → Start a program. Set Program to your virtual environment's `python.exe`, Arguments to `organizer.py --cli --dry-run` (initially), and Start in to the project folder. After testing, remove `--dry-run` for automatic moves.

**Linux cron example:**
```cron
0 * * * * /path/to/project/.venv/bin/python /path/to/project/organizer.py --cli
```
On macOS, use `launchd` for a startup/login job.

## Safety notes

- Test with a dedicated folder and Dry-run first. Do not start with your entire drive.
- Duplicate cleaning asks for confirmation and uses the system Recycle Bin/Trash; it does not permanently delete directly.
- Undo restores moves recorded in `journal.json`; it does not reverse duplicate recycling or restore files manually changed outside the app.
- `overwrite` replaces an existing destination file. The safer default is `rename`.
- Desktop notifications are attempted through Plyer after successful moves; whether they appear depends on OS notification permissions and desktop support. The watch mode uses periodic polling rather than a separate filesystem event service.
