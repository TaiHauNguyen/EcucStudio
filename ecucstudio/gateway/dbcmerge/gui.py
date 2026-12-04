"""Window of the DBC merge: one page.

1 DBC files.  2 Nodes of the files: select several + Merge = one new node (double-click its name to rename it,
Split = back to the old nodes); double-click Moves to: the node goes to the CAN channel of another DBC file and takes
its messages along.  3 Messages that change: a message whose transmitters and receivers are all in one new node is
internal and is not written (click the box to write it anyway; any other message can be switched off; a moved
message: moved or not).  Write DBC files: <name>_merged.dbc of each file that changes (Options: folder, suffix,
gateway) and a list of the changes (.csv).
"""
from __future__ import annotations

import os
import re
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from ...gui.theme import init_style
from ...gui.widgets import FilterEntry
from ..ethdb.gui import _edit_cell, _first_line, _settings, _tree
from . import core
from .config import MergeConfig
from .move import ORIGINAL

TITLE = "DBC Merge"
SETTINGS_KEY = "dbcmerge_file"
ON, OFF = "☑", "☐"
GRAY, RED = "#888888", "#c62828"
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class OptionsDialog(tk.Toplevel):
    def __init__(self, master, cfg: MergeConfig):
        super().__init__(master)
        self.title("Options")
        self.transient(master)
        self.cfg, self.ok_pressed = cfg, False
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Output folder (empty = next to each DBC):").grid(row=0, column=0, sticky="w", pady=3)
        self.out = tk.StringVar(value=cfg.output_dir)
        ttk.Entry(f, textvariable=self.out, width=60).grid(row=0, column=1, sticky="w", pady=3)
        ttk.Button(f, text="…", width=3, command=self.browse).grid(row=0, column=2, padx=4)
        ttk.Label(f, text="Name of the new file: <name> +").grid(row=1, column=0, sticky="w", pady=3)
        self.suffix = tk.StringVar(value=cfg.suffix)
        ttk.Entry(f, textvariable=self.suffix, width=20).grid(row=1, column=1, sticky="w", pady=3)
        gf = ttk.LabelFrame(f, text="Node moved to another channel: its messages from / to the other nodes",
                            padding=8)
        gf.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.mode = tk.StringVar(value="orig" if cfg.gateway == ORIGINAL else "gw")
        self.gw = tk.StringVar(value="" if cfg.gateway == ORIGINAL else cfg.gateway)
        ttk.Radiobutton(gf, text="go through the gateway node:", variable=self.mode, value="gw").grid(
            row=0, column=0, sticky="w")
        ttk.Entry(gf, textvariable=self.gw, width=20).grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(gf, text="(empty = the node that is in both files)", foreground=GRAY).grid(row=0, column=2,
                                                                                             sticky="w")
        ttk.Radiobutton(gf, text="keep the names of the other nodes (they are added to the new channel's nodes)",
                        variable=self.mode, value="orig").grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        bar = ttk.Frame(f)
        bar.grid(row=3, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(bar, text="OK", command=self.ok).pack(side="left", padx=4)
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="left")

    def browse(self):
        p = filedialog.askdirectory(parent=self, title="Output folder")
        if p:
            self.out.set(p)

    def ok(self):
        gw = self.gw.get().strip()
        if self.mode.get() == "gw" and gw and not NAME_RE.fullmatch(gw):
            messagebox.showerror(TITLE, f"'{gw}' is not a node name.", parent=self)
            return
        self.cfg.gateway = ORIGINAL if self.mode.get() == "orig" else gw
        self.cfg.output_dir = self.out.get().strip()
        self.cfg.suffix = self.suffix.get().strip()
        self.ok_pressed = True
        self.destroy()


class DbcMergeWindow:
    def __init__(self, win, path: str | None = None):
        self.win = win
        self.cfg = MergeConfig()
        self.plan: core.MergePlan | None = None
        self.dirty = False
        self._build()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        if not path:
            s = _settings()
            last = s.get(SETTINGS_KEY) if s is not None else ""
            path = last if last and os.path.isfile(last) else None
        if path:
            self.open_file(path)
        else:
            self.refresh()

    # ------------------------------------------------------------------ layout
    def _build(self):
        w = self.win
        tb = ttk.Frame(w, padding=(8, 6))
        tb.pack(fill="x")
        for text, cmd in (("New", self.new), ("Open…", self.open_dialog), ("Save", self.save),
                          ("Options…", self.options)):
            ttk.Button(tb, text=text, command=cmd).pack(side="left", padx=(0, 4))
        self.file_label = ttk.Label(tb, text="", foreground="#555555")
        self.file_label.pack(side="left", padx=12)
        ttk.Button(tb, text="Write DBC files", command=self.write).pack(side="right")

        outer = ttk.PanedWindow(w, orient="vertical")
        outer.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        pw = ttk.PanedWindow(outer, orient="horizontal")
        outer.add(pw, weight=6)
        self.win.after(150, lambda: pw.sashpos(0, max(420, int(pw.winfo_width() * 0.34))))

        left = ttk.Frame(pw)
        pw.add(left, weight=2)
        lf = ttk.LabelFrame(left, text="1  DBC files", padding=6)
        lf.pack(fill="x")
        bar = ttk.Frame(lf)
        bar.pack(fill="x")
        ttk.Button(bar, text="Add…", command=self.add_dbc).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove_dbc).pack(side="left", padx=4)
        self.dbc_list = tk.Listbox(lf, height=5, activestyle="none", selectmode="extended")
        self.dbc_list.pack(fill="x", pady=(4, 0))

        nf = ttk.LabelFrame(left, text="2  Nodes", padding=6)
        nf.pack(fill="both", expand=True, pady=(8, 0))
        bar = ttk.Frame(nf)
        bar.pack(fill="x")
        ttk.Button(bar, text="Merge", command=self.merge).pack(side="left")
        ttk.Button(bar, text="Split", command=self.split).pack(side="left", padx=4)
        ttk.Label(nf, text="Select several nodes (Ctrl+click) + Merge = one new node.  Double-click New node: "
                           "rename it.  Split: the new node becomes the old nodes again.  Right-click a node (or "
                           "double-click Moves to): move it to the CAN channel of another DBC file with its "
                           "messages.",
                  foreground=GRAY, wraplength=400).pack(fill="x", pady=(4, 2))
        f, self.node_tv = _tree(nf, (("node", "Node", 105, False), ("new", "New node", 95, False),
                                     ("to", "Moves to", 120, False), ("tx", "TX", 36, False), ("rx", "RX", 36, False),
                                     ("files", "DBC files", 140, True)), height=16)
        f.pack(fill="both", expand=True)
        self.node_tv.tag_configure("merged", foreground="#1f5fa8")
        self.node_tv.bind("<Double-1>", self._node_double)
        self.node_tv.bind("<F2>", lambda e: self.rename_selected())
        self.node_tv.bind("<Button-3>", self._node_menu)

        right = ttk.Frame(pw)
        pw.add(right, weight=3)
        mf = ttk.LabelFrame(right, text="3  Messages that change", padding=6)
        mf.pack(fill="both", expand=True)
        bar = ttk.Frame(mf)
        bar.pack(fill="x")
        self.filter = FilterEntry(bar, on_change=lambda _t: self.show_messages(), width=32,
                                  placeholder="<Search message / node>")
        self.filter.pack(side="left")
        self.summary = ttk.Label(bar, text="", foreground="#555555")
        self.summary.pack(side="left", padx=10)
        ttk.Label(mf, text="☐ = not written: internal (sender and every receiver are in the same new node) or not "
                           "moved (see Note).  Click the box: write / move it anyway or leave it out.  * = by hand.",
                  foreground=GRAY).pack(fill="x", pady=(4, 2))
        self.errors = ttk.Label(mf, text="", foreground=RED)
        self.errors.bind("<Configure>", lambda e: self.errors.configure(wraplength=max(200, e.width - 10)))
        cols = (("on", "", 32, False), ("msg", "Message", 160, False), ("from", "From (new)", 110, False),
                ("to", "To (new)", 150, False), ("was", "Before: from -> to", 190, False),
                ("id", "CAN id", 85, False), ("dbc", "DBC", 130, False), ("note", "Note", 320, True))
        f, self.msg_tv = _tree(mf, cols, height=22)
        f.pack(fill="both", expand=True)
        self.msg_frame_tree = f
        self.msg_tv.tag_configure("off", foreground=GRAY)
        self.msg_tv.tag_configure("moved", foreground="#1f5fa8")
        self.msg_tv.tag_configure("conflict", foreground=RED)
        self.msg_tv.bind("<Button-1>", self._msg_click)
        self._rows: dict[str, tuple] = {}           # iid -> (DbcPlan, MsgPlan)

        lf = ttk.LabelFrame(outer, text="Log", padding=4)
        outer.add(lf, weight=1)
        self.log_text = tk.Text(lf, height=6, wrap="word")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log_text.tag_configure("error", foreground=RED)
        self.log_text.tag_configure("warning", foreground="#a15c00")

    def log(self, text, tag=None):
        self.log_text.insert("end", text + "\n", tag or ())
        self.log_text.see("end")

    # ------------------------------------------------------------------ file
    def _title(self):
        name = os.path.basename(self.cfg.path) if self.cfg.path else "(not saved)"
        self.win.title(f"{TITLE} - {name}{' *' if self.dirty else ''}")
        self.file_label.configure(text=self.cfg.path or "")

    def changed(self):
        self.dirty = True
        self.refresh()

    def ask_save(self) -> bool:
        if not self.dirty or not (self.cfg.dbcs or self.cfg.path):
            return True
        r = messagebox.askyesnocancel(TITLE, "Save the changes?", parent=self.win)
        if r is None:
            return False
        return self.save() if r else True

    def new(self):
        """Start again from nothing: no DBC files, no new nodes, default options."""
        if not self.ask_save():
            return
        self.cfg = MergeConfig()
        self.dirty = False
        s = _settings()             # the window opens empty next time, until this one is saved
        if s is not None and s.pop(SETTINGS_KEY, None):
            try:
                s.save()
            except OSError:
                pass
        self.log("New: Add… the DBC files.")
        self.refresh()

    def open_dialog(self):
        if not self.ask_save():
            return
        p = filedialog.askopenfilename(parent=self.win, title="Open",
                                       filetypes=[("DBC merge settings", "*.json"), ("All files", "*.*")])
        if p:
            self.open_file(p)

    def open_file(self, path):
        try:
            self.cfg = MergeConfig.load(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return
        self.dirty = False
        self._remember()
        self.refresh()

    def _remember(self):
        s = _settings()
        if s is not None and self.cfg.path:
            s[SETTINGS_KEY] = self.cfg.path
            try:
                s.save()
            except OSError:
                pass

    def save(self, path: str | None = None) -> bool:
        if path or not self.cfg.path:
            p = path or filedialog.asksaveasfilename(parent=self.win, title="Save", defaultextension=".json",
                                                     initialfile="DbcMerge.json",
                                                     filetypes=[("DBC merge settings", "*.json")])
            if not p:
                return False
            dbcs = self.cfg.dbc_paths()
            self.cfg.path = os.path.abspath(p)
            self.cfg.dbcs = dbcs
        try:
            self.cfg.save()
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return False
        self.dirty = False
        self._remember()
        self._title()
        self.log(f"Saved {self.cfg.path}")
        return True

    def close(self):
        if self.ask_save():
            self.win.destroy()

    def options(self):
        d = OptionsDialog(self.win, self.cfg)
        self.win.wait_window(d)
        if d.ok_pressed:
            self.changed()
            self._log_moves()

    # ------------------------------------------------------------------ DBC files
    def add_dbc(self):
        ps = filedialog.askopenfilenames(parent=self.win, title="DBC files",
                                         filetypes=[("CAN database", "*.dbc"), ("All files", "*.*")])
        known = {os.path.normcase(p) for p in self.cfg.dbc_paths()}
        new = [os.path.abspath(p) for p in ps if os.path.normcase(os.path.abspath(p)) not in known]
        if new:
            self.cfg.dbcs = self.cfg.dbc_paths() + new
            self.changed()

    def remove_dbc(self):
        sel = set(self.dbc_list.curselection())
        if sel:
            self.cfg.dbcs = [p for i, p in enumerate(self.cfg.dbc_paths()) if i not in sel]
            self.changed()

    # ------------------------------------------------------------------ plan / views
    def refresh(self):
        self._title()
        self.dbc_list.delete(0, "end")
        for p in self.cfg.dbc_paths():
            self.dbc_list.insert("end", os.path.basename(p))
        self.plan = None
        errors = []
        if self.cfg.dbcs:
            try:
                self.plan = self.cfg.plan()
                errors = self.plan.errors + [e for d in self.plan.dbcs for e in d.errors]
            except (OSError, ValueError) as exc:
                errors = [_first_line(exc)]
        self.errors.configure(text="\n".join(errors))
        if errors:
            self.errors.pack(fill="x", before=self.msg_frame_tree)
        else:
            self.errors.pack_forget()
        self.show_nodes()
        self.show_messages()

    def _node_info(self) -> dict:
        info: dict[str, dict] = {}
        for d in (self.plan.dbcs if self.plan else []):
            for n in d.nodes:
                if n in d.added_nodes:                  # came with moved messages
                    continue
                i = info.setdefault(n, {"files": [], "tx": 0, "rx": 0})
                i["files"].append(d.name)
            for m in d.messages:
                if m.moved_from or m.absent:
                    continue
                for n in m.senders:
                    info.setdefault(n, {"files": [d.name], "tx": 0, "rx": 0})["tx"] += 1
                for n in m.receivers:
                    info.setdefault(n, {"files": [d.name], "tx": 0, "rx": 0})["rx"] += 1
        for g, members in self.cfg.groups.items():     # members that are in no file
            for n in members:
                info.setdefault(n, {"files": [], "tx": 0, "rx": 0})
        return info

    def show_nodes(self):
        tv = self.node_tv
        sel = set(tv.selection())
        tv.delete(*tv.get_children())
        info = self._node_info()
        order = [n for g in self.cfg.groups.values() for n in g] + [n for n in info if self.cfg.group_of(n) is None]
        for n in order:
            i = info.get(n, {"files": [], "tx": 0, "rx": 0})
            g = self.cfg.group_of(n)
            to = self.cfg.target_of(n)
            tv.insert("", "end", iid=n, values=(n, g or "", os.path.basename(to) if to else "", i["tx"], i["rx"],
                                                ", ".join(dict.fromkeys(i["files"])) or "(not in the files)"),
                      tags=("merged",) if g or to else ())
        tv.selection_set([n for n in sel if tv.exists(n)])

    def show_messages(self):
        tv = self.msg_tv
        tv.delete(*tv.get_children())
        self._rows = {}
        flt = self.filter.get_text().strip().lower()
        removed = changed = moved = stay = 0
        for di, d in enumerate(self.plan.dbcs if self.plan else []):
            for mi, m in enumerate(d.messages):
                if m.action == core.SAME:
                    continue
                if m.action == core.STAY:
                    stay += 1
                elif m.action == core.REMOVE:
                    removed += 1
                elif m.action == core.MOVE:
                    moved += 1
                else:
                    changed += 1
                senders, receivers = m.before
                text = " ".join([m.name, d.name, m.moved_from, m.action] + senders + receivers + m.new_senders
                                + m.new_receivers).lower()
                if flt and flt not in text:
                    continue
                on = ON if m.written else OFF
                was = f"{', '.join(senders) or core.DUMMY} -> {', '.join(receivers) or core.DUMMY}"
                if m.moved_from:
                    was += f"  ({m.moved_from})"
                frm = "" if m.absent else ", ".join(m.new_senders) or core.DUMMY
                to = ", ".join(m.new_receivers) or core.DUMMY if m.written else ""
                tag = "conflict" if m.conflict else "off" if not m.written else "moved" if m.moved_from else ""
                iid = f"{di}|{mi}"
                self._rows[iid] = (d, m)
                tv.insert("", "end", iid=iid, values=(on + (" *" if m.by_hand else ""), m.name, frm, to, was,
                                                      m.id_text, d.name, m.note), tags=(tag,) if tag else ())
        parts = ([f"{moved} moved"] if moved or stay else []) + ([f"{stay} not moved"] if stay else []) + [
            f"{removed} not written", f"{changed} changed"]
        self.summary.configure(text=", ".join(parts) if self.plan else "")

    # ------------------------------------------------------------------ nodes
    def _selected_nodes(self) -> list[str]:
        return list(self.node_tv.selection())

    def merge(self):
        sel = self._selected_nodes()
        if len(sel) < 2:
            messagebox.showinfo(TITLE, "Select the nodes that become one node (Ctrl+click), then Merge.",
                                parent=self.win)
            return
        groups = list(dict.fromkeys(g for g in (self.cfg.group_of(n) for n in sel) if g))
        name = simpledialog.askstring(TITLE, f"{', '.join(sel)} become one node.\nName of the new node:",
                                      initialvalue=groups[0] if groups else sel[0], parent=self.win)
        if not name or not self._name_ok(name.strip(), allowed=set(sel) | set(groups)):
            return
        nodes = []
        for n in sel:                       # a member of a group takes its whole group along
            g = self.cfg.group_of(n)
            nodes.append(g if g in groups else n)
        self.cfg.merge(list(dict.fromkeys(nodes)), name.strip())
        self.log(f"{', '.join(self.cfg.groups[name.strip()])} -> {name.strip()}")
        self.changed()

    def _name_ok(self, name: str, allowed=()) -> bool:
        if not NAME_RE.fullmatch(name):
            messagebox.showerror(TITLE, "A node name starts with a letter and has letters, digits and _ only.",
                                 parent=self.win)
            return False
        info = self._node_info()
        if name not in allowed and (name in self.cfg.groups or (name in info and self.cfg.group_of(name) is None)):
            messagebox.showerror(TITLE, f"There is already a node {name}.", parent=self.win)
            return False
        return True

    def split(self):
        groups = list(dict.fromkeys(g for g in (self.cfg.group_of(n) for n in self._selected_nodes()) if g))
        if not groups:
            messagebox.showinfo(TITLE, "Select a node of a new node, then Split.", parent=self.win)
            return
        for g in groups:
            self.cfg.split(g)
        self.log(f"split {', '.join(groups)}")
        self.changed()

    def rename_selected(self):
        sel = self._selected_nodes()
        g = self.cfg.group_of(sel[0]) if sel else None
        if g:
            name = simpledialog.askstring(TITLE, "Name of the new node:", initialvalue=g, parent=self.win)
            if name and name.strip() != g and self._name_ok(name.strip(), allowed=set(self.cfg.groups[g])):
                self.cfg.rename(g, name.strip())
                self.changed()

    def _files_menu(self, parent, node: str) -> tk.Menu:
        """Menu of the DBC files: the CAN channel *node* (with its new node) moves to."""
        menu = tk.Menu(parent, tearoff=0)
        key = self.cfg.group_of(node) or node
        now = self.cfg.target_of(node)
        for p in self.cfg.dbc_paths():
            mark = "● " if now and os.path.normcase(p) == os.path.normcase(now) else "   "
            menu.add_command(label=f"{mark}{os.path.basename(p)}", command=lambda p=p: self._set_move(key, p))
        menu.add_separator()
        menu.add_command(label="(stays on its channel)", command=lambda: self._set_move(key, ""))
        return menu

    def _move_menu(self, node: str, event):
        self._files_menu(self.win, node).tk_popup(event.x_root, event.y_root)

    def _node_menu(self, event):
        """Right-click on a node: move it to another channel, merge, split."""
        row = self.node_tv.identify_row(event.y)
        if not row:
            return
        if row not in self.node_tv.selection():
            self.node_tv.selection_set(row)
        sel = self._selected_nodes()
        key = self.cfg.group_of(row) or row
        menu = tk.Menu(self.win, tearoff=0)
        menu.add_cascade(label=f"Move {key} to the CAN channel of", menu=self._files_menu(menu, row))
        menu.add_separator()
        menu.add_command(label="Merge the selected nodes…", command=self.merge,
                         state="normal" if len(sel) > 1 else "disabled")
        menu.add_command(label="Split", command=self.split,
                         state="normal" if any(self.cfg.group_of(n) for n in sel) else "disabled")
        menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _set_move(self, key: str, dbc: str):
        self.cfg.move(key, dbc)
        self.log(f"{key} moves to the channel of {os.path.basename(dbc)}" if dbc else f"{key} stays")
        self.changed()
        self._log_moves()

    def _log_moves(self):
        """What the moves do: messages moved, the gateway used on the new channel (see Options)."""
        for d in (self.plan.dbcs if self.plan else []):
            for i in d.infos:
                if " messages moved" in i:
                    self.log("  " + i)

    def _node_double(self, event):
        row, col = self.node_tv.identify_row(event.y), self.node_tv.identify_column(event.x)
        if row and col == "#3":
            self._move_menu(row, event)
            return "break"
        g = self.cfg.group_of(row) if row else None
        if col != "#2" or not g:
            return

        def done(text):
            if text and text != g and self._name_ok(text, allowed=set(self.cfg.groups[g])):
                self.cfg.rename(g, text)
                self.changed()
        _edit_cell(self.node_tv, row, col, g, done)

    # ------------------------------------------------------------------ messages
    def _msg_click(self, event):
        if self.msg_tv.identify_column(event.x) != "#1":
            return
        row = self.msg_tv.identify_row(event.y)
        if not row or not self.plan or row not in self._rows:
            return
        _d, m = self._rows[row]
        if m.conflict:
            self.log(f"{m.name} cannot be moved: {m.note}", "warning")
            return "break"
        if m.absent:                                # not moved: move it
            self.cfg.set_move(m.name, True, m.move_default)
        elif m.moved_from and not (m.internal or m.extra_nm):
            if m.action == core.REMOVE and m.name in self.cfg.remove:
                self.cfg.set_kept(m.name, False, written=True)
            else:                                   # moved: leave it where it is
                self.cfg.set_move(m.name, False, m.move_default)
        else:
            self.cfg.set_kept(m.name, m.internal or m.extra_nm, written=m.action == core.REMOVE)
        self.changed()
        return "break"

    # ------------------------------------------------------------------ write
    def write(self):
        if not self.plan:
            messagebox.showinfo(TITLE, "Add the DBC files and merge nodes first.", parent=self.win)
            return
        if not self.plan.ok:
            messagebox.showerror(TITLE, "Fix the errors first (red text above the messages).", parent=self.win)
            return
        if not self.cfg.groups and not self.cfg.moves:
            messagebox.showinfo(TITLE, "Merge nodes or move a node to another channel first.", parent=self.win)
            return
        try:
            results = core.write_all(self.plan)
        except (OSError, ValueError) as exc:
            self.log("[ERROR] " + _first_line(exc), "error")
            return
        for r in results:
            if r.skipped:
                self.log(f"{os.path.basename(r.dbc)}: nothing changes, not written")
                continue
            moved = f"{len(r.moved)} moved in, " if r.moved else ""
            self.log(f"{r.output}  ({moved}{len(r.removed)} messages not written, {r.changed} changed; list: "
                     f"{os.path.basename(r.changes)})")
            for i in r.infos:
                self.log(f"  {i}")
            for w in r.warnings:
                self.log(f"  [WARNING] {w}", "warning")
            if r.check:
                self.log(f"  [ERROR] the new file: {r.check}", "error")
        for w in self.plan.warnings:
            self.log(f"[WARNING] {w}", "warning")
        if self.cfg.path:
            self.save()


def open_dbcmerge(master: tk.Misc | None = None, path: str | None = None):
    """Open the window in a Toplevel of *master* or in its own root window."""
    from ...gui.startup import bring_to_front, show_main_window
    if master is None:
        root = tk.Tk()
        init_style(root)
        root.dbcmerge = DbcMergeWindow(root, path)
        show_main_window(root, TITLE, None, "1400x860")
        return root
    top = tk.Toplevel(master)
    top.geometry("1400x860")
    top.dbcmerge = DbcMergeWindow(top, path)
    bring_to_front(top)
    return top


def main(path: str | None = None):
    root = open_dbcmerge(None, path)
    root.mainloop()
