#!/usr/bin/env python3
"""Smart File Organizer - GUI + CLI internship project."""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import logging
import queue
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:  # headless machine: --cli mode still works
    tk = filedialog = messagebox = ttk = None

APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"
RULES_DIR = APP_DIR / "rules"
JOURNAL_FILE = APP_DIR / "journal.json"

DEFAULT_TYPES = {
    "Images": [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".heic"],
    "Documents": [".doc", ".docx", ".odt", ".rtf", ".txt", ".md"],
    "PDFs": [".pdf"],
    "Spreadsheets": [".xls", ".xlsx", ".csv", ".ods"],
    "Presentations": [".ppt", ".pptx", ".odp"],
    "Videos": [".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm"],
    "Audio": [".mp3", ".wav", ".aac", ".flac", ".ogg", ".m4a"],
    "Archives": [".zip", ".rar", ".7z", ".tar", ".gz"],
    "Code": [".py", ".cpp", ".c", ".java", ".js", ".html", ".css", ".php", ".sql"],
    "Executables": [".exe", ".msi", ".bat", ".sh", ".app"],
}
DEFAULT_IGNORE = [".crdownload", "*.crdownload", "*.part", "*.tmp", "*.download", ".DS_Store", "desktop.ini"]
IGNORED_DIRS = {"Images", "Documents", "PDFs", "Spreadsheets", "Presentations",
                "Videos", "Audio", "Archives", "Code", "Executables", "Others",
                "_Duplicates", "_Duplicates_Report"}

def load_config():
    if not CONFIG_FILE.exists():
        cfg = {"source_dir": str(Path.home() / "Downloads"),
               "destination_dir": "", "organize_by": "type",
               "date_source": "smart", "recursive": False,
               "watch_interval_seconds": 5, "min_file_age_seconds": 3,
               "conflict_strategy": "rename", "file_types": DEFAULT_TYPES,
               "custom_rules": []}
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return cfg
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    cfg.setdefault("file_types", DEFAULT_TYPES)
    cfg.setdefault("organize_by", "type")
    cfg.setdefault("date_source", "smart")
    cfg.setdefault("conflict_strategy", "rename")
    cfg.setdefault("watch_interval_seconds", 5)
    cfg.setdefault("min_file_age_seconds", 3)
    cfg.setdefault("recursive", False)
    cfg.setdefault("custom_rules", [])
    cfg.setdefault("ignore_patterns", DEFAULT_IGNORE)
    return cfg

def save_config(cfg):
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

def log_setup():
    logging.basicConfig(filename=APP_DIR / "organizer.log", level=logging.INFO,
                        format="%(asctime)s | %(levelname)s | %(message)s",
                        encoding="utf-8")
    return logging.getLogger("SmartFileOrganizer")

def image_taken_date(path):
    try:
        from PIL import Image
        from PIL.ExifTags import TAGS
        with Image.open(path) as img:
            exif = img.getexif()
            for key, value in exif.items():
                if TAGS.get(key) in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
                    return datetime.strptime(str(value), "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass
    return None

def pdf_date(path):
    try:
        import fitz
        with fitz.open(path) as doc:
            raw = doc.metadata.get("creationDate") or doc.metadata.get("modDate")
        if raw and raw.startswith("D:") and len(raw) >= 10:
            return datetime.strptime(raw[2:10], "%Y%m%d")
    except Exception:
        pass
    return None

def pdf_contains(path, phrase):
    """Search extractable PDF text for a custom-rule keyword."""
    try:
        import fitz
        with fitz.open(path) as doc:
            text = " ".join(page.get_text() for page in doc).lower()
        return phrase.lower() in text
    except Exception:
        return False

def notify_user(title, message):
    """Send a desktop notification when Plyer and a desktop environment are available."""
    try:
        from plyer import notification
        notification.notify(title=title, message=message, timeout=4)
    except Exception:
        # Notifications are optional; logging still records the event.
        pass

def file_date(path, source="smart"):
    if source in ("smart", "created") and path.suffix.lower() in {
        ".jpg", ".jpeg", ".tif", ".tiff", ".png", ".webp"
    }:
        dt = image_taken_date(path)
        if dt:
            return dt
    if source == "smart" and path.suffix.lower() == ".pdf":
        dt = pdf_date(path)
        if dt:
            return dt
    stat = path.stat()
    if source == "created":
        stamp = getattr(stat, "st_birthtime", None)
        if stamp is None:
            stamp = stat.st_ctime if sys.platform.startswith("win") else stat.st_mtime
    else:
        stamp = stat.st_mtime
    return datetime.fromtimestamp(stamp)

def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def load_plugins():
    plugins = []
    RULES_DIR.mkdir(exist_ok=True)
    for file in RULES_DIR.glob("*.py"):
        if file.name.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location("organizer_plugin_" + file.stem, file)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if callable(getattr(module, "classify", None)):
                plugins.append((file.name, module.classify))
        except Exception as exc:
            logging.exception("Could not load plugin %s: %s", file.name, exc)
    return plugins

class Organizer:
    def __init__(self, cfg, log_callback=None):
        self.cfg = cfg
        self.log_callback = log_callback or (lambda message: None)
        self.logger = logging.getLogger("SmartFileOrganizer")
        self.stop_event = threading.Event()
        self.plugins = load_plugins()
        self._previewed = set()   # avoids repeating the same dry-run line every watch cycle

    def say(self, message):
        self.log_callback(message)
        self.logger.info(message)

    def source(self):
        return Path(self.cfg["source_dir"]).expanduser().resolve()

    def destination(self):
        raw = self.cfg.get("destination_dir") or self.cfg["source_dir"]
        return Path(raw).expanduser().resolve()

    def managed_folders(self):
        names = set(IGNORED_DIRS) | set(self.cfg["file_types"])
        for rule in self.cfg.get("custom_rules", []):
            parts = Path(rule.get("destination", "")).parts
            if parts and "{" not in parts[0]:
                names.add(parts[0])
        return names

    def files(self):
        src, dest = self.source(), self.destination()
        managed = self.managed_folders()
        ignore = self.cfg.get("ignore_patterns", DEFAULT_IGNORE)
        iterator = src.rglob("*") if self.cfg.get("recursive") else src.iterdir()
        for path in iterator:
            try:
                if not path.is_file():
                    continue
                if any(fnmatch.fnmatch(path.name.lower(), pat.lower()) for pat in ignore):
                    continue
                rel = path.relative_to(src)
                if src == dest and len(rel.parts) > 1 and rel.parts[0] in managed:
                    continue          # already-organized folders
                if dest != src and dest in path.parents:
                    continue
                yield path
            except (OSError, ValueError):
                continue

    def category(self, path):
        suffix = path.suffix.lower()
        for name, extensions in self.cfg["file_types"].items():
            if suffix in [x.lower() for x in extensions]:
                return name
        return "Others"

    def target_folder(self, path):
        dt = file_date(path, self.cfg.get("date_source", "smart"))
        category = self.category(path)
        # Custom JSON rules have priority.
        for rule in self.cfg.get("custom_rules", []):
            match = rule.get("match", {})
            ext_ok = not match.get("extension") or path.suffix.lower() in [
                x.lower() for x in match["extension"]]
            name_ok = not match.get("name_contains") or match["name_contains"].lower() in path.name.lower()
            pdf_phrase = match.get("pdf_text_contains")
            pdf_ok = not pdf_phrase or (path.suffix.lower() == ".pdf" and pdf_contains(path, pdf_phrase))
            if ext_ok and name_ok and pdf_ok:
                return self.destination() / rule["destination"].format(
                    year=dt.strftime("%Y"), month=dt.strftime("%m"),
                    month_name=dt.strftime("%B"), category=category)
        # Drop-in Python plugins: classify(path) returns folder name or None.
        for plugin_name, classify in self.plugins:
            try:
                folder = classify(path)
                if folder:
                    self.say(f"Plugin {plugin_name} matched {path.name}")
                    return self.destination() / str(folder)
            except Exception as exc:
                self.say(f"Plugin error ({plugin_name}): {exc}")
        mode = self.cfg.get("organize_by", "type")
        if mode == "date":
            return self.destination() / dt.strftime("%Y") / dt.strftime("%m-%B")
        if mode == "type_date":
            return self.destination() / category / dt.strftime("%Y") / dt.strftime("%m-%B")
        return self.destination() / category

    def unique_path(self, target):
        n = 1
        while target.exists():
            target = target.with_name(f"{target.stem} ({n}){target.suffix}")
            n += 1
        return target

    def move_one(self, path, dry_run=False):
        try:
            if time.time() - path.stat().st_mtime < self.cfg.get("min_file_age_seconds", 3):
                return
            key = (str(path), path.stat().st_mtime)
            if dry_run and key in self._previewed:
                return False
            folder = self.target_folder(path)
            target = folder / path.name
            if target.resolve() == path.resolve():
                return
            status = "normal"
            if target.exists():
                strategy = self.cfg.get("conflict_strategy", "rename")
                if strategy == "skip":
                    self.say(f"SKIP: {path.name} (name conflict)")
                    return
                if strategy == "overwrite":
                    status = "overwrite"
                elif strategy == "keep_newer":
                    if path.stat().st_mtime <= target.stat().st_mtime:
                        self.say(f"SKIP: {path.name} (destination is newer)")
                        return
                    status = "overwrite"
                else:
                    target = self.unique_path(target)
                    status = "renamed"
            self.say(f"{'PREVIEW' if dry_run else 'MOVE'}: {path} -> {target} [{status}]")
            if dry_run:
                self._previewed.add(key)
                return False
            target.parent.mkdir(parents=True, exist_ok=True)
            if status == "overwrite" and target.exists():
                target.unlink()
            shutil.move(str(path), str(target))
            self.add_journal(path, target)
            return True
        except Exception as exc:
            self.say(f"ERROR: {path.name}: {exc}")

    def add_journal(self, src, dst):
        try:
            entries = json.loads(JOURNAL_FILE.read_text(encoding="utf-8")) if JOURNAL_FILE.exists() else []
        except json.JSONDecodeError:
            entries = []
        entries.append({"src": str(src), "dst": str(dst), "time": datetime.now().isoformat()})
        JOURNAL_FILE.write_text(json.dumps(entries, indent=2), encoding="utf-8")

    def run_once(self, dry_run=False):
        count = moved = 0
        for path in list(self.files()):
            if self.move_one(path, dry_run):
                moved += 1
            count += 1
        self.say(f"Finished scan. Files checked: {count}")
        if moved:   # one summary notification instead of one per file
            notify_user("Smart File Organizer", f"Moved {moved} file(s).")

    def watch(self, dry_run=False):
        self.stop_event.clear()
        self._previewed.clear()
        self.say("Watch mode started. Press Stop to end monitoring.")
        while not self.stop_event.is_set():
            self.run_once(dry_run)
            self.stop_event.wait(max(1, int(self.cfg.get("watch_interval_seconds", 5))))
        self.say("Watch mode stopped.")

    def stop(self):
        self.stop_event.set()

    def undo(self):
        if not JOURNAL_FILE.exists():
            self.say("Nothing to undo.")
            return
        entries = json.loads(JOURNAL_FILE.read_text(encoding="utf-8"))
        remaining = []
        restored = 0
        for entry in reversed(entries):
            src, dst = Path(entry["src"]), Path(entry["dst"])
            if not dst.exists():
                continue
            if src.exists():
                src = self.unique_path(src)
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            self.say(f"UNDO: {dst} -> {src}")
            restored += 1
        JOURNAL_FILE.write_text(json.dumps(remaining, indent=2), encoding="utf-8")
        self.say(f"Undo completed: {restored} file(s) restored.")

    def find_duplicates(self):
        """Scan source + destination trees (including organized folders).
        Groups by size first, hashes only same-size files, keeps the oldest copy."""
        by_size, seen = {}, set()
        for root in {self.source(), self.destination()}:
            for path in root.rglob("*"):
                try:
                    if not path.is_file() or path in seen:
                        continue
                    seen.add(path)
                    by_size.setdefault(path.stat().st_size, []).append(path)
                except OSError:
                    continue
        duplicates, wasted = [], 0
        for size, paths in by_size.items():
            if size == 0 or len(paths) < 2:
                continue
            groups = {}
            for p in paths:
                try:
                    groups.setdefault(sha256(p), []).append(p)
                except OSError:
                    continue
            for group in groups.values():
                if len(group) > 1:
                    group.sort(key=lambda p: p.stat().st_mtime)
                    duplicates.extend(group[1:])
                    wasted += size * (len(group) - 1)
        return duplicates, wasted

class OrganizerGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Smart File Organizer")
        self.root.geometry("900x650")
        self.cfg = load_config()
        self.messages = queue.Queue()
        self.organizer = Organizer(self.cfg, self.queue_log)
        self.worker = None
        self.dry_var = tk.BooleanVar(value=True)
        self.build()
        self.refresh_log()

    def queue_log(self, message):
        self.messages.put(message)

    def build(self):
        frame = ttk.Frame(self.root, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="SMART FILE ORGANIZER", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Organize • Monitor • Detect duplicates • Undo",
                  font=("Segoe UI", 10)).pack(anchor="w", pady=(0, 12))
        paths = ttk.LabelFrame(frame, text="Folders", padding=10)
        paths.pack(fill="x")
        self.source_var = tk.StringVar(value=self.cfg.get("source_dir", ""))
        self.dest_var = tk.StringVar(value=self.cfg.get("destination_dir", ""))
        self.path_row(paths, "Source", self.source_var)
        self.path_row(paths, "Destination (optional)", self.dest_var)
        options = ttk.Frame(frame)
        options.pack(fill="x", pady=10)
        ttk.Label(options, text="Organize by").pack(side="left")
        self.mode_var = tk.StringVar(value=self.cfg.get("organize_by", "type"))
        ttk.Combobox(options, textvariable=self.mode_var, values=["type", "date", "type_date"],
                     state="readonly", width=12).pack(side="left", padx=6)
        ttk.Checkbutton(options, text="Dry-run (preview only)", variable=self.dry_var).pack(side="left", padx=12)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=4)
        ttk.Button(buttons, text="Start Organizing", command=self.start_once).pack(side="left", padx=3)
        ttk.Button(buttons, text="Start Watch", command=self.start_watch).pack(side="left", padx=3)
        ttk.Button(buttons, text="Stop Watch", command=self.stop_watch).pack(side="left", padx=3)
        ttk.Button(buttons, text="Find Duplicates", command=self.duplicates).pack(side="left", padx=3)
        ttk.Button(buttons, text="Undo Moves", command=self.undo).pack(side="left", padx=3)
        ttk.Button(buttons, text="Save Settings", command=self.save).pack(side="left", padx=3)
        ttk.Label(frame, text="Live activity log", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(12, 4))
        self.log_box = tk.Text(frame, height=22, wrap="word", state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True)
        ttk.Label(frame, text="Tip: Keep Dry-run enabled until you are happy with the preview.",
                  foreground="#555").pack(anchor="w", pady=(6, 0))

    def path_row(self, parent, label, variable):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text=label, width=23).pack(side="left")
        ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True, padx=5)
        ttk.Button(row, text="Browse", command=lambda: variable.set(
            filedialog.askdirectory() or variable.get())).pack(side="left")

    def save(self):
        self.cfg["source_dir"] = self.source_var.get().strip()
        self.cfg["destination_dir"] = self.dest_var.get().strip()
        self.cfg["organize_by"] = self.mode_var.get()
        save_config(self.cfg)
        self.queue_log("Settings saved to config.json")

    def prepare(self):
        self.save()
        if not Path(self.cfg["source_dir"]).expanduser().is_dir():
            messagebox.showerror("Folder error", "Please choose an existing source folder.")
            return False
        return True

    def start_once(self):
        if self.prepare():
            self.run_thread(lambda: self.organizer.run_once(self.dry_var.get()))

    def start_watch(self):
        if self.prepare():
            self.run_thread(lambda: self.organizer.watch(self.dry_var.get()))

    def run_thread(self, target):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("Already running", "A task is already running.")
            return
        self.worker = threading.Thread(target=target, daemon=True)
        self.worker.start()

    def stop_watch(self):
        self.organizer.stop()

    def duplicates(self):
        if not self.prepare():
            return
        def task():
            duplicates, wasted = self.organizer.find_duplicates()
            self.organizer.say(f"Duplicate copies found: {len(duplicates)} | Potential space: {wasted / (1024*1024):.2f} MB")
            for p in duplicates:
                self.organizer.say(f"DUPLICATE CANDIDATE: {p}")
            self.root.after(0, lambda: self.show_duplicate_options(duplicates, wasted))
        self.run_thread(task)

    def show_duplicate_options(self, duplicates, wasted):
        if not duplicates:
            messagebox.showinfo("Duplicate report", "No duplicate files found.")
            return
        answer = messagebox.askyesno(
            "Duplicate report",
            f"Found {len(duplicates)} extra duplicate copy/copies.\\n"
            f"Potential space: {wasted / (1024*1024):.2f} MB.\\n\\n"
            "Send these extra copies to the Recycle Bin / Trash?\\n"
            "The first copy in each group will be kept.")
        if not answer:
            return
        try:
            from send2trash import send2trash
        except ImportError:
            messagebox.showerror("Dependency missing", "Install dependencies with: pip install -r requirements.txt")
            return
        moved = 0
        for path in duplicates:
            try:
                send2trash(str(path))
                moved += 1
                self.organizer.say(f"Sent to Recycle Bin: {path}")
            except Exception as exc:
                self.organizer.say(f"Could not recycle {path}: {exc}")
        self.organizer.say(f"Recycle operation complete: {moved} file(s).")

    def undo(self):
        if messagebox.askyesno("Confirm undo", "Restore files moved by the organizer?"):
            self.run_thread(self.organizer.undo)

    def refresh_log(self):
        try:
            while True:
                msg = self.messages.get_nowait()
                self.log_box.configure(state="normal")
                self.log_box.insert("end", msg + "\\n")
                self.log_box.see("end")
                self.log_box.configure(state="disabled")
        except queue.Empty:
            pass
        self.root.after(150, self.refresh_log)

def main():
    parser = argparse.ArgumentParser(description="Smart File Organizer")
    parser.add_argument("--cli", action="store_true", help="run one command-line organization pass")
    parser.add_argument("--dry-run", action="store_true", help="preview only (CLI mode)")
    parser.add_argument("--source", help="override source directory")
    parser.add_argument("--by", choices=["type", "date", "type_date"])
    args = parser.parse_args()
    log_setup()
    cfg = load_config()
    if args.source:
        cfg["source_dir"] = args.source
    if args.by:
        cfg["organize_by"] = args.by
    if args.cli:
        if not Path(cfg["source_dir"]).expanduser().is_dir():
            parser.error("source directory does not exist; set it in config.json or use --source")
        org = Organizer(cfg, print)
        org.run_once(args.dry_run)
    else:
        if tk is None:
            parser.error("tkinter is not installed; use --cli")
        root = tk.Tk()
        OrganizerGUI(root)
        root.mainloop()

if __name__ == "__main__":
    main()
