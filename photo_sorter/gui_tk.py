"""Visual gallery GUI (tkinter): one gallery for every source.

Thumbnails grid, free Hebrew/English search, source/category/people
filters, duplicates, delete recommendations, name-a-person tagging,
delete everywhere with approval. Phone (all /sdcard via ADB), local
folders, Google Drive / OneDrive mirrors and Takeout all land in the
same index, so the gallery shows everything together.
"""
from pathlib import Path

THUMB = 140


def run_gui(db_path: Path, trash_dir: Path):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from .categories import CATEGORIES
    from .core import (Index, LocalClipTagger, adb_devices, delete_files,
                       delete_recommendations, duplicate_groups,
                       is_software_photo, scan_files, scan_folder, search)
    from .people import People

    try:
        from PIL import Image, ImageTk
        have_pil = True
    except Exception:
        have_pil = False

    index = Index(db_path)
    people = People(db_path)
    root = tk.Tk()
    root.title("גלריית תמונות אחת - חיים המלך")
    root.geometry("1180x760")

    status = tk.StringVar(value=f"באינדקס: {index.count()} תמונות מכל המקורות")
    query = tk.StringVar()
    source_filter = tk.StringVar(value="כל המקורות")
    use_clip = tk.BooleanVar(value=False)
    show_software = tk.BooleanVar(value=False)  # personal gallery first
    current = []          # Photo objects currently shown
    selected = set()      # paths
    thumb_refs = []       # keep PhotoImage alive
    cell_widgets = {}

    # ---- toolbar
    top = tk.Frame(root)
    top.pack(fill="x", padx=8, pady=6)

    search_row = tk.Frame(root)
    search_row.pack(fill="x", padx=8, pady=2)
    tk.Button(search_row, text="חפש", command=lambda: do_search()).pack(side="right", padx=3)
    entry = ttk.Combobox(search_row, textvariable=query, width=44,
                         values=list(CATEGORIES.keys()) +
                         ["בחורה בלונדינית", "אישה+ים", "אני+בחורה"])
    entry.pack(side="right", padx=3)
    entry.bind("<Return>", lambda e: do_search())
    tk.Label(search_row, text="חיפוש חופשי (עברית/אנגלית/שם אדם):").pack(side="right")
    sources_box = ttk.Combobox(search_row, textvariable=source_filter, width=20,
                               values=["כל המקורות"])
    sources_box.pack(side="right", padx=6)
    sources_box.bind("<<ComboboxSelected>>", lambda e: do_search())
    tk.Checkbutton(search_row, text="הצג תמונות תוכנה/פרויקטים",
                   variable=show_software,
                   command=lambda: do_search()).pack(side="right", padx=6)

    # ---- thumbnail grid (scrollable canvas)
    wrap = tk.Frame(root)
    wrap.pack(fill="both", expand=True, padx=8, pady=4)
    canvas = tk.Canvas(wrap, bg="#222222")
    scrollbar = tk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
    grid = tk.Frame(canvas, bg="#222222")
    grid_id = canvas.create_window((0, 0), window=grid, anchor="nw")
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")
    grid.bind("<Configure>",
              lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>",
                lambda e: canvas.itemconfig(grid_id, width=e.width))
    canvas.bind_all("<MouseWheel>",
                    lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

    def thumb_for(path):
        if not have_pil:
            return None
        try:
            with Image.open(path) as im:
                im = im.convert("RGB")
                im.thumbnail((THUMB, THUMB))
                return ImageTk.PhotoImage(im)
        except Exception:
            return None

    def toggle_select(path, frame):
        if path in selected:
            selected.discard(path)
            frame.configure(bg="#222222", highlightbackground="#222222")
        else:
            selected.add(path)
            frame.configure(bg="#1f5fa8", highlightbackground="#4da3ff")
        status.set(f"נבחרו {len(selected)} מתוך {len(current)} מוצגות")

    def show(photos, note=""):
        nonlocal current, thumb_refs, cell_widgets
        current = photos
        selected.clear()
        thumb_refs = []
        cell_widgets = {}
        for child in grid.winfo_children():
            child.destroy()
        cols = max(2, canvas.winfo_width() // (THUMB + 14) or 6)
        people_map = people.all_map()
        for i, p in enumerate(photos[:600]):  # grid cap; search narrows down
            cell = tk.Frame(grid, bg="#222222", highlightthickness=3,
                            highlightbackground="#222222", padx=4, pady=4)
            cell.grid(row=i // cols, column=i % cols, sticky="n")
            img = thumb_for(p.path)
            if img:
                thumb_refs.append(img)
                lbl = tk.Label(cell, image=img, bg="#222222")
            else:
                lbl = tk.Label(cell, text="🖼", font=("Segoe UI", 40),
                               bg="#222222", fg="#cccccc", width=4, height=2)
            lbl.pack()
            names = people_map.get(p.path, []) + list(p.people)
            label = Path(p.path).name[:22]
            if names:
                label += "\n" + ", ".join(sorted(set(names)))[:22]
            elif p.tag_names():
                label += "\n" + ", ".join(p.tag_names()[:2])[:22]
            tk.Label(cell, text=label, bg="#222222", fg="#eeeeee",
                     font=("Segoe UI", 8), wraplength=THUMB).pack()
            for widget in (cell, lbl):
                widget.bind("<Button-1>",
                            lambda e, path=p.path, f=cell: toggle_select(path, f))
                widget.bind("<Double-Button-1>",
                            lambda e, path=p.path: open_photo(path))
            cell_widgets[p.path] = cell
        canvas.yview_moveto(0)
        extra = " (מוצגות 600 ראשונות, צמצם בחיפוש)" if len(photos) > 600 else ""
        status.set(note or f"מוצגות {len(photos)} תמונות{extra}")

    def open_photo(path):
        import os
        import subprocess
        from .procutil import run_hidden
        import sys
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # noqa: S606 - user's own file
            elif sys.platform == "darwin":
                run_hidden(["open", path])
            else:
                run_hidden(["xdg-open", path])
        except Exception as e:
            messagebox.showerror("פתיחה", str(e))

    def refresh_sources():
        sources = sorted({p.effective_source() for p in index.all()})
        sources_box["values"] = ["כל המקורות"] + sources

    def do_search():
        photos = index.all()
        explicit = show_software.get() or any(
            w in query.get() for w in ("תוכנה", "פרויקט", "software"))
        if not explicit:
            photos = [p for p in photos if not is_software_photo(p)]
        if source_filter.get() != "כל המקורות":
            photos = [p for p in photos
                      if p.effective_source() == source_filter.get()]
        results = search(photos, query.get(), people_map=people.all_map())
        show(results, f"חיפוש '{query.get()}': {len(results)} תוצאות")

    def tagger_or_warn():
        if not use_clip.get():
            return None
        tagger = LocalClipTagger()
        if not tagger.available:
            messagebox.showwarning(
                "אין מודל מקומי",
                "CLIP לא מותקן/לא במטמון. תויג לפי חוקים.\n"
                "pip install open-clip-torch, ואז מה-CLI: scan --clip --allow-download")
            return None
        return tagger

    def store(photos, note, stats=None):
        tagger = tagger_or_warn()
        todo = photos
        if stats is not None:
            changed = set(stats.get("changed_paths", []))
            todo = [p for p in photos if p.path in changed]
        if tagger:
            for i, p in enumerate(todo, 1):
                tagger.tag(p)
                vec = tagger.embed(p)
                if vec:
                    index.set_embedding(p.path, vec)
                status.set(f"מתייג רק חדשות/שונות {i}/{len(todo)}")
                root.update_idletasks()
        index.upsert_many(photos)
        if stats and stats.get("missing_paths"):
            index.mark_missing(stats["missing_paths"])
        refresh_sources()
        show(photos, note + f" | באינדקס {index.count()}")

    def do_scan_folder():
        folder = filedialog.askdirectory(title="בחר תיקיית תמונות / גיבוי מסונכרן")
        if not folder:
            return
        status.set("בודק שינויים מול הזיכרון...")
        root.update_idletasks()
        stats = {}
        photos = scan_folder(Path(folder), existing=index.existing_map(),
                             stats_out=stats)
        store(photos, f"{folder}: {stats['new']} חדשות, "
                      f"{stats['changed']} שונו, "
                      f"{stats['unchanged']} ללא שינוי, "
                      f"{stats['missing']} נעלמו", stats=stats)

    def do_phone_all():
        # Every ready phone, each its own adb:<serial> source.
        from .sources import adb_pull_all
        devices, err = adb_devices()
        if not devices:
            messagebox.showerror(
                "ADB", err or "לא נמצא טלפון מוכן. חבר USB, הפעל "
                "USB debugging ואשר RSA בטלפון (adb-list לפרטים)")
            return
        dest = Path.home() / ".photo_sorter" / "phone_mirror"
        for serial in devices:
            status.set(f"מושך את כל התמונות מהטלפון {serial} "
                       "(כל /sdcard)...")
            root.update_idletasks()
            pull_stats = {}
            paths, remote_map = adb_pull_all(
                serial, dest, stats_out=pull_stats,
                progress=lambda i, n: (
                    status.set(f"בודק שינויים בטלפון {i}/{n}"),
                    root.update_idletasks()))
            stats = {}
            photos = scan_files(
                paths, source=f"adb:{serial}",
                remote_map=remote_map,
                existing=index.existing_map(), stats_out=stats,
                complete=bool(pull_stats.get("complete")))
            store(photos,
                  f"מהטלפון {serial}: {len(photos)} תמונות · "
                  f"{stats['new']} חדשות, {stats['changed']} שונו, "
                  f"{stats['unchanged']} ללא שינוי, "
                  f"{stats['missing']} נעלמו", stats=stats)

    def do_scan_pc():
        """Whole-PC scan dialog: drives/user folders, include/exclude."""
        from . import computer
        saved = computer.load_config()
        win = tk.Toplevel(root)
        win.title("סריקת כל המחשב")
        win.geometry("640x520")
        user_only = tk.BooleanVar(value=saved["user_only"])
        tk.Checkbutton(
            win, text="רק תיקיות משתמש (Pictures/Desktop/Downloads/"
                      "Documents/Videos ומסונכרנות)",
            variable=user_only).pack(anchor="e", padx=10, pady=6)
        tk.Label(win, text="כוננים (ריק = כל הכוננים), למשל: C D").pack(
            anchor="e", padx=10)
        drives_var = tk.StringVar(value=" ".join(saved["drives"]))
        tk.Entry(win, textvariable=drives_var, width=60).pack(padx=10, pady=2)
        tk.Label(win, text="תיקיות נוספות לסריקה (אחת בכל שורה):").pack(
            anchor="e", padx=10)
        include_box = tk.Text(win, height=4, width=70)
        include_box.insert("1.0", "\n".join(saved["include"]))
        include_box.pack(padx=10, pady=2)
        tk.Label(win, text="תיקיות להחרגה (אחת בכל שורה):").pack(
            anchor="e", padx=10)
        exclude_box = tk.Text(win, height=4, width=70)
        exclude_box.insert("1.0", "\n".join(saved["exclude"]))
        exclude_box.pack(padx=10, pady=2)
        tk.Label(win, wraplength=600, justify="right",
                 text="תמיד מוחרג: Windows, Program Files, AppData, "
                      "מטמונים, והתוכנית עצמה (אינדקס/פח/מראות/מודלים). "
                      "סריקה אינקרמנטלית: קבצים שלא השתנו מדולגים.").pack(
            anchor="e", padx=10, pady=6)
        preview = tk.Label(win, text="", wraplength=600, justify="right")
        preview.pack(anchor="e", padx=10)

        def choices():
            lines = lambda box: [ln.strip() for ln in
                                 box.get("1.0", "end").splitlines() if ln.strip()]
            return {"user_only": user_only.get(),
                    "drives": drives_var.get().replace(",", " ").split() or None,
                    "include": lines(include_box),
                    "exclude": lines(exclude_box)}

        def do_preview():
            stats = computer.count_pc_files(**choices())
            preview.configure(
                text=f"תצוגה מקדימה: {stats['count']} תמונות, "
                     f"{stats['bytes'] / 1e9:.2f}GB, שורשים: "
                     + ", ".join(stats["roots"]))

        def do_run():
            ch = choices()
            computer.save_config({"include": ch["include"],
                                  "exclude": ch["exclude"],
                                  "drives": ch["drives"] or [],
                                  "user_only": ch["user_only"]})
            win.destroy()
            status.set("בודק שינויים בכל המחשב מול הזיכרון...")
            root.update_idletasks()
            existing = index.existing_map()
            photos, stats = computer.scan_pc(
                existing=existing,
                progress=lambda n, p: (status.set(f"בודק שינויים: {n}"),
                                       root.update_idletasks()), **ch)
            tagger = tagger_or_warn()
            if tagger:
                changed = set(stats["changed_paths"])
                todo = [p for p in photos if p.path in changed]
                for i, p in enumerate(todo, 1):
                    tagger.tag(p)
                    vec = tagger.embed(p)
                    if vec:
                        index.set_embedding(p.path, vec)
                    status.set(f"מתייג {i}/{len(todo)}")
                    root.update_idletasks()
            index.upsert_many(photos)
            if stats.get("missing_paths"):
                index.mark_missing(stats["missing_paths"])
            refresh_sources()
            show(photos, f"מהמחשב: {len(photos)} תמונות "
                         f"({stats['new']} חדשות, {stats['changed']} שונו, "
                         f"{stats['unchanged']} ללא שינוי, "
                         f"{stats['missing']} נעלמו) "
                         f"| באינדקס {index.count()} מכל המקורות")

        row = tk.Frame(win)
        row.pack(pady=10)
        tk.Button(row, text="תצוגה מקדימה", command=do_preview).pack(
            side="right", padx=4)
        tk.Button(row, text="סרוק את המחשב", command=do_run).pack(
            side="right", padx=4)
        tk.Button(row, text="ביטול", command=win.destroy).pack(
            side="right", padx=4)

    def do_sources():
        from .sources import discover_all
        devices, _ = adb_devices()
        report = discover_all(serial=devices[0] if devices else "")
        lines = ["תיקיות מסונכרנות במחשב:"]
        lines += [f"• {f['label']}: {f['path']}" for f in report["local_folders"]]
        lines.append("\nאפליקציות גיבוי בטלפון:")
        lines += [f"• {a['name']}" for a in report["phone_apps"]] or ["• לא נמצא טלפון"]
        lines.append("\nGoogle Photos: ה-API רואה רק תוכן שהאפליקציה יצרה; "
                     "לספרייה מלאה: Takeout.")
        messagebox.showinfo("מקומות גיבוי וסנכרון", "\n".join(lines))

    def do_duplicates():
        groups = duplicate_groups(index.all())
        photos = [p for g in groups for p in g]
        show(photos, f"{len(groups)} קבוצות כפילויות, {len(photos)} עותקים")

    def do_recommend():
        recs = delete_recommendations(index.all())
        show([r["photo"] for r in recs],
             f"{len(recs)} המלצות מחיקה - בחר ולחץ מחק (עם אישור)")

    def do_name_person():
        if not selected:
            messagebox.showinfo("תיוג אדם", "בחר תמונות בגלריה קודם (לחיצה)")
            return
        win = tk.Toplevel(root)
        win.title("מי בתמונות הנבחרות?")
        tk.Label(win, text=f"שם האדם ב-{len(selected)} התמונות הנבחרות:").pack(padx=10, pady=6)
        name_var = tk.StringVar()
        box = ttk.Combobox(win, textvariable=name_var, width=30,
                           values=[p["name"] for p in people.list_people()])
        box.pack(padx=10, pady=4)
        box.focus_set()

        def apply():
            name = name_var.get().strip()
            if name:
                people.tag_paths(sorted(selected), name)
                status.set(f"תויגו {len(selected)} תמונות בשם {name}")
            win.destroy()
            do_search()
        tk.Button(win, text="תייג", command=apply).pack(pady=8)
        box.bind("<Return>", lambda e: apply())

    def do_delete():
        if not selected:
            messagebox.showinfo("מחיקה", "בחר תמונות בגלריה קודם (לחיצה)")
            return
        if not messagebox.askyesno(
                "אישור מחיקה",
                f"למחוק {len(selected)} תמונות?\n"
                "עותקים מקומיים יועברו לפח מקומי (ניתן לשחזור).\n"
                "למחיקה גם מהטלפון/Drive/OneDrive השתמש ב-CLI: delete-everywhere"):
            return
        result = delete_files(sorted(selected), trash_dir, approved=True)
        index.remove(result["deleted"])
        refresh_sources()
        show(index.all(), f"נמחקו {len(result['deleted'])} (בפח המקומי)")

    tk.Button(top, text="📱 כל הטלפון (ADB)", command=do_phone_all).pack(side="right", padx=3)
    tk.Button(top, text="💻 כל המחשב", command=do_scan_pc).pack(side="right", padx=3)
    tk.Button(top, text="סרוק תיקייה", command=do_scan_folder).pack(side="right", padx=3)
    tk.Button(top, text="מקומות גיבוי", command=do_sources).pack(side="right", padx=3)
    tk.Checkbutton(top, text="תיוג CLIP מקומי", variable=use_clip).pack(side="right", padx=3)
    tk.Button(top, text="כפילויות", command=do_duplicates).pack(side="right", padx=3)
    tk.Button(top, text="המלצות מחיקה", command=do_recommend).pack(side="right", padx=3)
    tk.Button(top, text="🏷 תייג אדם", command=do_name_person).pack(side="right", padx=3)
    tk.Button(top, text="מחק נבחרות", command=do_delete).pack(side="right", padx=3)
    tk.Button(top, text="הכול", command=lambda: show(index.all())).pack(side="right", padx=3)

    tk.Label(root, textvariable=status, anchor="e").pack(fill="x", padx=8, pady=4)
    refresh_sources()
    root.after(200, lambda: show(index.all()))
    root.mainloop()
