"""Window of the ETH database generator: one page.

1 DBC files.  2 Ethernet ECUs: made from the DBC files (one per DBC ECU); select several + Merge = one new ECU.
3 Messages of the selected ECU: click the box to switch a message on / off; double-click From ECU / To ECU to choose
the sending / receiving ECUs by hand.  Generate.  "Use project Ethernet…" after the DaVinci import: the sockets
use the project's own Ethernet stack instead of the controller DaVinci makes from the file (adopt.py).
ECU names: double-click (or F2, right-click Rename) to rename an ECU; "ECU instance" = its name in its DaVinci project.
Ports and addresses follow the gateway generator: one socket per ECU on its port base, values of the user's Ethernet
nodes table ("Save as my default nodes" in the gateway window) when the ECU has a name of that table.
The rarely changed values (cluster, VLAN, schema, output folder, converter) are behind Options.
"""
from __future__ import annotations

import os
import queue
import re
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, simpledialog, ttk

from ...gui.theme import init_style
from ...gui.widgets import FilterEntry
from .. import nodes as eth_nodes
from ..base import SCHEMAS
from ..dbcread import bus_name
from .config import EthDbConfig, EthDbNode
from .planner import (RX, TX, Source, collection_text, dbc_ecu, from_table, make_plan, next_address,
                      nodes_from_dbc, prune, search, suggest_members)
from .writer import generate

TITLE = "ETH Database"
SETTINGS_KEY = "ethdb_network"
NETWORK_NAME = "EthDb_network.json"
ON, OFF, NA = "☑", "☐", "–"
NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
GRAY, RED = "#888888", "#c62828"


def _settings():
    try:
        from ...settings import Settings
        return Settings()
    except Exception:       # pragma: no cover
        return None


def _first_line(exc) -> str:
    lines = [x for x in str(exc).splitlines() if x.strip()]
    more = f"  (+{len(lines) - 1} more lines)" if len(lines) > 1 else ""
    return (lines[0] if lines else type(exc).__name__) + more


def _error_lines(exc, limit: int = 30) -> list[str]:
    """Every line of an error (the converter gives one per problem), at most *limit*."""
    lines = [x for x in str(exc).splitlines() if x.strip()] or [type(exc).__name__]
    more = [f"  (+{len(lines) - limit} more lines)"] if len(lines) > limit else []
    return lines[:limit] + more


def _node_table() -> list:
    """The user's Ethernet nodes table of the gateway generator (name, MAC, IPv4, port base)."""
    try:
        return eth_nodes.load(_settings())
    except Exception:           # no settings: no table
        return []


def _signals_text(names: list[str]) -> str:
    return ("signal " if len(names) == 1 else "signals ") + ", ".join(names[:4]) + (" …" if len(names) > 4 else "")


def _with_signals(message: str, by_signal: dict, flt: str) -> str:
    """Message name, with the signals the search found in it (when the search is not in the message name)."""
    sigs = by_signal.get(message) if flt and flt not in message.lower() else None
    return f"{message}  ▸ {', '.join(sigs[:3])}{' …' if len(sigs) > 3 else ''}" if sigs else message


def _tree(parent, columns, height=10):
    """Treeview with scroll bars; *columns*: (id, heading, width, stretch)."""
    f = ttk.Frame(parent)
    tv = ttk.Treeview(f, columns=[c[0] for c in columns], show="headings", height=height)
    for cid, text, width, stretch in columns:
        tv.heading(cid, text=text)
        tv.column(cid, width=width, stretch=stretch, anchor="center" if width <= 45 else "w")
    ys = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
    xs = ttk.Scrollbar(f, orient="horizontal", command=tv.xview)
    tv.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
    tv.grid(row=0, column=0, sticky="nsew")
    ys.grid(row=0, column=1, sticky="ns")
    xs.grid(row=1, column=0, sticky="ew")
    f.rowconfigure(0, weight=1)
    f.columnconfigure(0, weight=1)
    return f, tv


def _edit_cell(tv, item, column, value, done):
    """Entry over one cell of *tv*; *done(text)* on Enter / leaving the cell, nothing on Escape."""
    box = tv.bbox(item, column)
    if not box:
        return
    x, y, w, h = box
    var = tk.StringVar(value=value)
    e = ttk.Entry(tv, textvariable=var)
    e.place(x=x, y=y, width=max(w, 80), height=h)
    e.focus_set()
    e.select_range(0, "end")
    state = {"open": True}

    def close(save):
        if not state["open"]:
            return
        state["open"] = False
        text = var.get().strip()
        e.destroy()
        if save:
            done(text)
    e.bind("<Return>", lambda _e: close(True))
    e.bind("<KP_Enter>", lambda _e: close(True))
    e.bind("<FocusOut>", lambda _e: close(True))
    e.bind("<Escape>", lambda _e: close(False))


class NodePicker(tk.Toplevel):
    """Choose the DBC nodes of one Ethernet ECU (click a row to tick / untick)."""

    def __init__(self, master, ecu: str, rows: list[tuple[str, str, str, str]], chosen: set[str]):
        super().__init__(master)
        self.title(f"DBC nodes of {ecu}")
        self.transient(master)
        self.geometry("640x520")
        self.result = None
        self.chosen = set(chosen)
        ttk.Label(self, text=f"Tick the DBC nodes that become part of {ecu}. A node that is in another ECU "
                             f"moves here.", padding=(10, 8, 10, 4), wraplength=600).pack(fill="x")
        f, self.tv = _tree(self, (("on", "", 32, False), ("node", "DBC node", 170, False),
                                  ("attr", "ECU attribute", 120, False), ("buses", "Buses", 150, True),
                                  ("now", "Now in", 110, False)), height=18)
        f.pack(fill="both", expand=True, padx=10)
        for node, attr, buses, now in rows:
            self.tv.insert("", "end", iid=node, values=(ON if node in self.chosen else OFF, node, attr, buses,
                                                        now))
        self.tv.bind("<ButtonRelease-1>", self._click)
        self.tv.bind("<space>", lambda e: [self._toggle(i) for i in self.tv.selection()])
        bb = ttk.Frame(self, padding=10)
        bb.pack(fill="x")
        ttk.Button(bb, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bb, text="OK", command=self.ok).pack(side="right", padx=6)
        self.grab_set()

    def _click(self, event):
        item = self.tv.identify_row(event.y)
        if item and self.tv.identify_region(event.x, event.y) == "cell":
            self._toggle(item)

    def _toggle(self, node):
        if node in self.chosen:
            self.chosen.discard(node)
        else:
            self.chosen.add(node)
        self.tv.set(node, "on", ON if node in self.chosen else OFF)

    def ok(self):
        self.result = self.chosen
        self.destroy()


class PeerPicker(tk.Toplevel):
    """Choose the receiving ECUs (several: TX) or the sending ECU (one: RX) of a message.
    rows: (ECU, IPv4, port, "DBC" when the DBC gives it)."""

    def __init__(self, master, message: str, receivers: bool, rows: list[tuple[str, str, str, str]],
                 chosen: set[str], sender: str = ""):
        super().__init__(master)
        self.title(f"{'Receiving' if receivers else 'Sending'} ECU of {message}")
        self.transient(master)
        self.geometry("560x420")
        self.receivers = receivers
        self.result = None
        self.chosen = set(chosen)
        text = (f"Tick the Ethernet ECUs that receive {message}; {sender or 'the sender'} sends it to each of them "
                f"(1:N). Nothing ticked = as in the DBC." if receivers else
                f"Click the Ethernet ECU that sends {message} (now: {sender or 'none'}). It sends it to the receiving "
                f"ECUs.")
        ttk.Label(self, text=text, padding=(10, 8, 10, 4), wraplength=520).pack(fill="x")
        f, self.tv = _tree(self, (("on", "", 32, False), ("ecu", "Ethernet ECU", 160, False),
                                  ("ip", "IPv4", 120, False), ("port", "Port", 70, False),
                                  ("dbc", "In the DBC", 90, True)), height=12)
        f.pack(fill="both", expand=True, padx=10)
        for ecu, ip, port, dbc in rows:
            self.tv.insert("", "end", iid=ecu, values=(ON if ecu in self.chosen else OFF, ecu, ip, port, dbc))
        self.tv.bind("<ButtonRelease-1>", self._click)
        self.tv.bind("<space>", lambda e: [self._toggle(i) for i in self.tv.selection()])
        self.tv.bind("<Double-1>", lambda e: self.ok() if not self.receivers else None)
        bb = ttk.Frame(self, padding=10)
        bb.pack(fill="x")
        ttk.Button(bb, text="As in the DBC", command=self.reset).pack(side="left")
        ttk.Button(bb, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bb, text="OK", command=self.ok).pack(side="right", padx=6)
        self.grab_set()

    def _click(self, event):
        item = self.tv.identify_row(event.y)
        if item and self.tv.identify_region(event.x, event.y) == "cell":
            self._toggle(item)

    def _toggle(self, ecu):
        if not self.receivers:
            self.chosen = {ecu}
        elif ecu in self.chosen:
            self.chosen.discard(ecu)
        else:
            self.chosen.add(ecu)
        for i in self.tv.get_children():
            self.tv.set(i, "on", ON if i in self.chosen else OFF)

    def ok(self):
        self.result = self.chosen
        self.destroy()

    def reset(self):
        self.result = set()
        self.destroy()


class OptionsDialog(tk.Toplevel):
    FIELDS = (("output_dir", "Output folder", "dir"), ("converter", "Vector DBC converter", "exe"),
              ("cluster", "Ethernet cluster", ""), ("channel", "Channel (empty = VLAN<id>)", ""),
              ("vlan", "VLAN id", ""), ("netmask", "Netmask", ""))

    def __init__(self, master, cfg: EthDbConfig):
        super().__init__(master)
        self.title("Options")
        self.transient(master)
        self.cfg, self.ok_pressed = cfg, False
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        self.v = {}
        for i, (key, label, kind) in enumerate(self.FIELDS):
            ttk.Label(f, text=label + ":").grid(row=i, column=0, sticky="w", pady=3)
            val = getattr(cfg, key)
            v = tk.StringVar(value="" if val is None else str(val))
            ttk.Entry(f, textvariable=v, width=60 if kind else 20).grid(row=i, column=1, sticky="w", pady=3)
            if kind:
                ttk.Button(f, text="…", width=3, command=lambda k=key, t=kind: self.browse(k, t)).grid(
                    row=i, column=2, padx=4)
            self.v[key] = v
        n = len(self.FIELDS)
        ttk.Label(f, text="AUTOSAR schema:").grid(row=n, column=0, sticky="w", pady=3)
        self.v["schema"] = tk.StringVar(value=cfg.schema)
        ttk.Combobox(f, textvariable=self.v["schema"], values=SCHEMAS, state="readonly", width=17).grid(
            row=n, column=1, sticky="w", pady=3)
        ttk.Label(f, text="DaVinci 5.24 reads up to AUTOSAR_00049", foreground=GRAY).grid(
            row=n + 1, column=1, sticky="w")
        self.system = tk.BooleanVar(value=cfg.system)
        ttk.Checkbutton(f, text="Write the SYSTEM (/VehicleProject/System)", variable=self.system).grid(
            row=n + 2, column=1, sticky="w", pady=(6, 0))
        from .vlc import find
        exe = find(cfg.converter)
        ttk.Label(f, text=("Converter found: " + exe) if exe else "Converter not found: choose "
                  "LegacyDb2SystemDescrConverter.exe (in the SIP: Misc/LegacyDb2SystemDescrConverter/Application)",
                  foreground=GRAY if exe else RED, wraplength=560).grid(row=n + 3, column=0, columnspan=3,
                                                                       sticky="w", pady=(8, 0))
        # PDU collection (SoAd nPdu), as in the gateway generator
        col = cfg.collection
        cf = ttk.LabelFrame(f, text="PDU collection (several PDUs in one UDP datagram, SoAd nPdu)", padding=8)
        cf.grid(row=n + 4, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.c_on = tk.BooleanVar(value=col.enabled)
        ttk.Checkbutton(cf, text="Collect the PDUs an ECU sends (per receiving ECU)", variable=self.c_on).grid(
            row=0, column=0, columnspan=4, sticky="w")
        self.c_timeout = tk.StringVar(value=f"{col.timeout_ms:g}")
        self.c_buffer = tk.StringVar(value=str(col.buffer))
        self.c_mode = tk.StringVar(value=col.mode)
        self.c_cycle = tk.StringVar(value=str(col.immediate_cycle_ms))
        ttk.Label(cf, text="timeout ms:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(cf, textvariable=self.c_timeout, width=8).grid(row=1, column=1, sticky="w")
        ttk.Label(cf, text="buffer bytes:").grid(row=1, column=2, sticky="w", padx=(16, 0))
        ttk.Entry(cf, textvariable=self.c_buffer, width=8).grid(row=1, column=3, sticky="w")
        ttk.Radiobutton(cf, text="collect every PDU", variable=self.c_mode, value="all").grid(
            row=2, column=0, columnspan=2, sticky="w")
        ttk.Radiobutton(cf, text="send at once: event messages and cycle <= ms:", variable=self.c_mode,
                        value="cycle").grid(row=2, column=2, sticky="w", padx=(16, 0))
        ttk.Entry(cf, textvariable=self.c_cycle, width=6).grid(row=2, column=3, sticky="w")
        ttk.Label(cf, text="timeout = SoAd main function period or a multiple; buffer <= 1472 (8 header bytes per "
                           "PDU). One message: right-click → ETH send.", foreground=GRAY, wraplength=540).grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))
        bb = ttk.Frame(self, padding=(12, 0, 12, 12))
        bb.pack(fill="x")
        ttk.Button(bb, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bb, text="OK", command=self.ok).pack(side="right", padx=6)
        self.grab_set()

    def browse(self, key, kind):
        if kind == "dir":
            p = filedialog.askdirectory(parent=self, title="Output folder")
        else:
            p = filedialog.askopenfilename(parent=self, title="LegacyDb2SystemDescrConverter.exe",
                                           filetypes=[("Programs", "*.exe")])
        if p:
            self.v[key].set(p)

    def ok(self):
        vlan = self.v["vlan"].get().strip()
        if vlan and not vlan.isdigit():
            messagebox.showerror(TITLE, "The VLAN id is a number.", parent=self)
            return
        c = self.cfg
        c.output_dir = self.v["output_dir"].get().strip()
        c.converter = self.v["converter"].get().strip()
        c.cluster = self.v["cluster"].get().strip() or "EthernetCluster"
        c.channel = self.v["channel"].get().strip()
        c.vlan = int(vlan) if vlan else None
        c.netmask = self.v["netmask"].get().strip() or "255.255.255.0"
        c.schema = self.v["schema"].get() or c.schema
        c.system = bool(self.system.get())
        try:
            timeout, buffer, cycle = (float(self.c_timeout.get()), int(self.c_buffer.get()),
                                      int(self.c_cycle.get() or 0))
        except ValueError:
            messagebox.showerror(TITLE, "PDU collection: timeout, buffer and cycle are numbers.", parent=self)
            return
        col = c.collection
        col.enabled, col.timeout_ms, col.buffer = bool(self.c_on.get()), timeout, buffer
        col.mode, col.immediate_cycle_ms = self.c_mode.get() or "all", cycle
        self.ok_pressed = True
        self.destroy()


class ProjectEthDialog(tk.Toplevel):
    """After the DaVinci import: drop the derived Eth controller / EthIf / EthSM / ComM / TcpIp, the sockets of the
    ETH database use the project's own Ethernet stack (adopt.py)."""
    KEY = "ethdb_projects"          # settings: ECU -> .dpa

    def __init__(self, master, cfg: EthDbConfig, ecu: str):
        super().__init__(master)
        self.title(f"Use the project's Ethernet - {ecu}")
        self.transient(master)
        self.cfg, self.ecu, self.model, self.p = cfg, ecu, None, None
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="When the DaVinci project already has its Ethernet controller: run this after the "
                          "DaVinci update that imported the ETH database. It removes the Eth controller, EthIf "
                          "controller, EthSM network, ComM channel / user and TcpIp controller / address that "
                          "DaVinci made from the file (DaVinci remembers it: later updates do not make them again); "
                          "the sockets of the file use the TcpIp address below. Close the project in DaVinci first.",
                  wraplength=640, foreground=GRAY).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text="DaVinci project:").grid(row=1, column=0, sticky="w", pady=(10, 3))
        s = _settings()
        known = (s.get(self.KEY) or {}) if s is not None else {}
        self.dpa = tk.StringVar(value=known.get(ecu, "") if isinstance(known, dict) else "")
        ttk.Entry(f, textvariable=self.dpa, width=70).grid(row=1, column=1, sticky="we", pady=(10, 3))
        ttk.Button(f, text="…", width=3, command=self.browse).grid(row=1, column=2, padx=4, pady=(10, 3))
        ttk.Label(f, text="TcpIp address:").grid(row=2, column=0, sticky="w", pady=3)
        self.addr = ttk.Combobox(f, state="readonly", width=50)
        self.addr.grid(row=2, column=1, sticky="w", pady=3)
        self.addr.bind("<<ComboboxSelected>>", lambda e: self.check(self._chosen()))
        self.text = tk.Text(f, height=14, width=100, wrap="word", relief="flat", background="#f7f7f7")
        self.text.grid(row=3, column=0, columnspan=3, sticky="nsew", pady=(8, 4))
        self.text.tag_configure("warning", foreground="#b26a00")
        self.text.tag_configure("error", foreground=RED)
        f.rowconfigure(3, weight=1)
        f.columnconfigure(1, weight=1)
        bar = ttk.Frame(f)
        bar.grid(row=4, column=0, columnspan=3, sticky="e")
        self.apply_btn = ttk.Button(bar, text="Apply", command=self.apply, state="disabled")
        self.apply_btn.pack(side="left", padx=4)
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="left")
        if self.dpa.get():
            self.after(50, self.check)

    def _chosen(self) -> str:
        i = self.addr.current()
        return self.p.addrs[i].path if self.p and 0 <= i < len(self.p.addrs) else ""

    def browse(self):
        p = filedialog.askopenfilename(parent=self, title="DaVinci project", filetypes=[("DaVinci project", "*.dpa")])
        if p:
            self.dpa.set(p)
            self.check()

    def _show(self, lines):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for line, tag in lines:
            self.text.insert("end", line + "\n", tag or ())
        self.text.configure(state="disabled")

    def check(self, local: str = ""):
        from . import adopt
        self.apply_btn.configure(state="disabled")
        try:
            self.model = adopt.load_model(self.dpa.get().strip())
            self.p = p = adopt.plan(self.model, self.cfg, self.ecu, local)
        except Exception as exc:            # shown in the dialog
            self._show([(f"{_first_line(exc)}", "error")])
            return
        self.addr["values"] = [a.label for a in p.addrs]
        if p.local in p.addrs:
            self.addr.current(p.addrs.index(p.local))
        lines = [(f"Remove (made by DaVinci from the ETH database): {len(p.remove)}", None)]
        lines += [(f"    {self.model.path_of(el)}", None) for el in p.remove]
        if p.done:
            lines.append((f"Removed earlier: {', '.join(p.done)}", None))
        lines += [(f"Socket group {self.model.path_of(g)}  ->  {p.local.path if p.local else '?'}", None)
                  for g in p.groups]
        lines += [(f"[WARNING] {w}", "warning") for w in p.warnings]
        if not p.pending():
            lines.append(("Nothing to change.", None))
        self._show(lines)
        if p.local is not None and p.pending():
            self.apply_btn.configure(state="normal")

    def apply(self):
        from . import adopt
        try:
            saved = adopt.apply(self.model, self.p)
        except Exception as exc:            # shown in the dialog
            self._show([(f"{_first_line(exc)}", "error")])
            return
        s = _settings()
        if s is not None:
            known = s.get(self.KEY)
            known = dict(known) if isinstance(known, dict) else {}
            known[self.ecu] = self.dpa.get().strip()
            s[self.KEY] = known
            try:
                s.save()
            except OSError:
                pass
        self.apply_btn.configure(state="disabled")
        lines = [(i, None) for i in self.p.infos]
        lines += [(f"saved {f}  (old file: .bak)", None) for f in saved] or [("Nothing to change.", None)]
        lines.append(("Open the project in DaVinci (or update it) and validate.", None))
        self._show(lines)


class EthDbWindow:
    def __init__(self, win, path: str | None = None):
        self.win = win
        self.cfg = EthDbConfig()
        self.src: Source | None = None
        self.plan = None
        self.dirty = False
        self._busy = False
        self._q: queue.Queue = queue.Queue()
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
        self.gen_btn = ttk.Button(tb, text="Generate", command=self.generate)
        self.gen_btn.pack(side="right")
        ttk.Button(tb, text="Use project Ethernet…", command=self.use_project_eth).pack(side="right", padx=4)

        outer = ttk.PanedWindow(w, orient="vertical")
        outer.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        pw = ttk.PanedWindow(outer, orient="horizontal")
        outer.add(pw, weight=6)
        # left part (DBC files, ECUs) about a third of the width
        self.win.after(150, lambda: pw.sashpos(0, max(440, int(pw.winfo_width() * 0.36))))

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

        ef = ttk.LabelFrame(left, text="2  Ethernet ECUs", padding=6)
        ef.pack(fill="both", expand=True, pady=(8, 0))
        bar = ttk.Frame(ef)
        bar.pack(fill="x")
        ttk.Button(bar, text="Merge", command=self.merge).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove_ecu).pack(side="left", padx=4)
        ttk.Label(ef, text="Select several (Ctrl+click) + Merge = one new ECU.  Double-click a cell: change it "
                           "(ECU = name in the network, ECU instance = name in its DaVinci project, empty = the same; "
                           "Port = port base: the ECU sends and receives on it).",
                  foreground=GRAY, wraplength=430).pack(fill="x", pady=(4, 2))
        f, self.ecu_tv = _tree(ef, (("name", "ECU", 100, False), ("inst", "ECU instance", 95, False),
                                    ("ip", "IPv4", 95, False), ("port", "Port", 50, False),
                                    ("nodes", "DBC nodes", 160, True)), height=14)
        f.pack(fill="both", expand=True)
        self.ecu_tv.tag_configure("none", foreground=GRAY)
        self.ecu_tv.bind("<<TreeviewSelect>>", self._ecu_selected)
        self.ecu_tv.bind("<Double-1>", self._ecu_double)
        self.ecu_tv.bind("<Delete>", lambda e: self.remove_ecu())
        self.ecu_tv.bind("<F2>", lambda e: self.rename_selected())
        self.ecu_tv.bind("<Button-3>", self._ecu_menu)

        right = ttk.Frame(pw)
        pw.add(right, weight=3)
        mf = ttk.LabelFrame(right, text="3  Messages", padding=6)
        mf.pack(fill="both", expand=True)
        self.msg_frame = mf
        bar = ttk.Frame(mf)
        bar.pack(fill="x")
        self.filter = FilterEntry(bar, on_change=lambda _t: self.show_messages(), width=32,
                                  placeholder="<Search message / signal>")
        self.filter.pack(side="left")
        self.summary = ttk.Label(bar, text="", foreground="#555555")
        self.summary.pack(side="left", padx=10)
        # SoAd PDU collection (nPdu) of the PDUs the ECU sends, per receiving ECU
        self.collect = ttk.Label(mf, text="", foreground="#2e7d32")
        self.collect.bind("<Configure>", lambda e: self.collect.configure(wraplength=max(200, e.width - 10)))
        self.collect.pack(fill="x", pady=(4, 0))
        self.hint = ttk.Label(mf, text="Click the box: on / off.  Double-click From ECU / To ECU: choose the sending / "
                                       "receiving ECUs; Header id: change it; ETH send (TX): collect / at once.  "
                                       "* = set by "
                                       "hand.  Gray: not possible or internal (see Note).", foreground=GRAY)
        self.hint.pack(fill="x", pady=(4, 2))
        self.errors = ttk.Label(mf, text="", foreground=RED)        # shown only when the plan has errors
        self.errors.bind("<Configure>", lambda e: self.errors.configure(wraplength=max(200, e.width - 10)))
        # search hits in the DBC files that are not messages of this ECU (shown only while searching)
        self.found = ttk.Label(mf, text="", foreground="#1f5fa8")
        self.found.bind("<Configure>", lambda e: self.found.configure(wraplength=max(200, e.width - 10)))
        cols = (("on", "", 32, False), ("dir", "Dir", 40, False), ("msg", "Message", 175, False),
                ("from", "From ECU", 110, False), ("to", "To ECU", 160, False), ("bus", "Bus", 70, False),
                ("id", "CAN id", 80, False), ("cycle", "Cycle", 48, False), ("sigs", "Signals", 52, False),
                ("hid", "Header id", 90, False), ("send", "ETH send", 75, False), ("note", "Note", 360, True))
        f, self.msg_tv = _tree(mf, cols, height=22)
        f.pack(fill="both", expand=True)
        self.msg_tv.tag_configure("off", foreground=GRAY)
        self.msg_tv.tag_configure("na", foreground="#aaaaaa")
        self.msg_tv.tag_configure("error", foreground=RED)
        self.msg_tv.bind("<ButtonRelease-1>", self._msg_click)
        self.msg_tv.bind("<Double-1>", self._msg_double)
        self.msg_tv.bind("<space>", lambda e: self.toggle_selected())
        self.msg_tv.bind("<Button-3>", self._msg_menu)

        logf = ttk.Frame(outer)
        outer.add(logf, weight=1)
        self.log_text = tk.Text(logf, height=5, wrap="word", font=("Consolas", 9))
        sb = ttk.Scrollbar(logf, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log_text.tag_configure("error", foreground=RED)
        self.log_text.tag_configure("warning", foreground="#a15c00")

    # ------------------------------------------------------------------ log, background work
    def log(self, text, tag=None):
        self.log_text.insert("end", text + "\n", tag or ())
        self.log_text.see("end")

    def _run(self, label, fn, done, failed=None):
        """Run *fn* in the background, then *done(result)*; on an error log it and call *failed()*."""
        if self._busy:
            return
        self._busy = True
        self.win.configure(cursor="watch")
        self.log(label + " …")

        def work():
            try:
                self._q.put((done, failed, fn(), None))
            except Exception as exc:            # shown in the log
                self._q.put((done, failed, None, (exc, traceback.format_exc())))
        threading.Thread(target=work, daemon=True).start()
        self.win.after(100, self._poll)

    def _poll(self):
        try:
            done, failed, result, err = self._q.get_nowait()
        except queue.Empty:
            self.win.after(100, self._poll)
            return
        self._busy = False
        self.win.configure(cursor="")
        if err:
            lines = _error_lines(err[0])
            self.log("[ERROR] " + lines[0], "error")
            for line in lines[1:]:
                self.log("        " + line, "error")
            if failed:
                failed()
            return
        done(result)

    # ------------------------------------------------------------------ file
    def _title(self):
        name = os.path.basename(self.cfg.path) if self.cfg.path else "(not saved)"
        self.win.title(f"{TITLE} - {name}{' *' if self.dirty else ''}")
        self.file_label.configure(text=self.cfg.path or "")

    def changed(self, replan=True):
        self.dirty = True
        self._title()
        if replan:
            self.replan()

    def ask_save(self) -> bool:
        if not self.dirty or not (self.cfg.dbcs or self.cfg.nodes or self.cfg.path):
            return True
        r = messagebox.askyesnocancel(TITLE, "Save the changes?", parent=self.win)
        if r is None:
            return False
        return self.save() if r else True

    def new(self):
        """Start again from nothing: no DBC files, no Ethernet ECUs, default options."""
        if self._busy or not self.ask_save():
            return
        self.cfg = EthDbConfig()
        self.src, self.plan, self.dirty = None, None, False
        s = _settings()             # the window opens empty next time, until this one is saved
        if s is not None and s.pop(SETTINGS_KEY, None):
            try:
                s.save()
            except OSError:
                pass
        self.log("New ETH database: Add… the DBC files.")
        self.refresh()

    def open_dialog(self):
        if self._busy or not self.ask_save():
            return
        p = filedialog.askopenfilename(parent=self.win, title="Open",
                                       filetypes=[("ETH database settings", "*.json"), ("All files", "*.*")])
        if p:
            self.open_file(p)

    def open_file(self, path):
        try:
            self.cfg = EthDbConfig.load(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return
        self.src, self.plan, self.dirty = None, None, False
        self._remember()
        self.refresh()
        if self.cfg.dbcs:
            self.load_source()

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
                                                     initialfile=NETWORK_NAME,
                                                     filetypes=[("ETH database settings", "*.json")])
            if not p:
                return False
            dbcs = self.cfg.dbc_paths()
            self.cfg.path = os.path.abspath(p)
            self.cfg.dbcs = dbcs            # absolute; written relative to the new folder
        try:
            self.cfg.save()
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return False
        self.dirty = False
        self._title()
        self._remember()
        return True

    def close(self):
        if self.ask_save():
            self.win.destroy()

    def options(self):
        d = OptionsDialog(self.win, self.cfg)
        self.win.wait_window(d)
        if d.ok_pressed:
            self.changed()

    # ------------------------------------------------------------------ DBC files
    def _wait(self) -> bool:
        if self._busy:
            self.log("Wait: the DBC files are being read.")
        return self._busy

    def add_dbc(self):
        """Add DBC files. A file of a bus that is already there (same DBName, e.g. its new version) replaces the
        old file. When the files cannot be read (converter error), nothing is added."""
        if self._wait():
            return
        ps = filedialog.askopenfilenames(parent=self.win, title="DBC files",
                                         filetypes=[("DBC", "*.dbc"), ("All files", "*.*")])
        if not ps:
            return
        before, was_dirty = list(self.cfg.dbcs), self.dirty
        files = self.cfg.dbc_paths()
        for p in (os.path.abspath(x) for x in ps):
            if any(os.path.normcase(p) == os.path.normcase(f) for f in files):
                continue
            try:
                bus = bus_name(p)
                old = next((f for f in files if os.path.isfile(f) and bus_name(f) == bus), "")
            except OSError as exc:
                self.log(f"[ERROR] {exc}", "error")
                continue
            if old:
                files[files.index(old)] = p
                self.log(f"{os.path.basename(p)} replaces {os.path.basename(old)}: both are the bus {bus} "
                         f"(DBName), one DBC file per bus.")
            else:
                files.append(p)
        if files == self.cfg.dbc_paths():
            return
        self.cfg.dbcs = files
        self.changed(replan=False)

        def undo():                 # keep the files that could be read
            self.cfg.dbcs, self.dirty = before, was_dirty
            self.log("The DBC files were not changed.", "error")
            self.refresh()
        self.load_source(failed=undo)

    def remove_dbc(self):
        if self._wait():
            return
        drop = set(self.dbc_list.curselection())
        if not drop:
            return
        self.cfg.dbcs = [p for i, p in enumerate(self.cfg.dbc_paths()) if i not in drop]
        self.changed(replan=False)
        self.load_source()

    def load_source(self, failed=None):
        if not self.cfg.dbcs:
            self.src = None
            self.refresh()
            return
        cfg = self.cfg
        from .vlc import find
        if not find(cfg.converter):
            self.log("[ERROR] The Vector DBC converter (LegacyDb2SystemDescrConverter.exe) was not found: "
                     "Options… → Vector DBC converter.", "error")
            self.src = None
            self.refresh()
            return

        def not_read():             # the list shows the files; the messages are empty until they can be read
            self.src = None
            self.refresh()

        def done(src):
            self.src = src
            gone, n = prune(self.cfg, src)
            if gone or n:
                self.log("Not in the DBC files any more, taken out: "
                         + ", ".join(([f"DBC nodes {', '.join(gone)} (from their Ethernet ECUs)"] if gone else [])
                                     + ([f"{n} message setting(s)"] if n else [])) + ".")
                self.changed(replan=False)
            errors = [x for x in src.notes if x.startswith("[error]")]
            if errors:
                self.log(f"The Vector DBC converter found {len(errors)} error(s) in the DBC files (DaVinci shows the "
                         "same when it imports them). It still wrote its output; the ETH database uses it. Correct "
                         "the DBC files if these ECUs matter:", "error")
                for x in errors:
                    self.log("  " + x, "error")
            warn = sum(n.startswith("[warning]") for n in src.notes)
            self.log(f"{len(src.dbs)} DBC file(s): {len(src.nodes)} nodes, {len(src.messages)} messages"
                     + (f" ({warn} converter warnings, as in a DaVinci DBC import)" if warn else "") + ".")
            if not self.cfg.nodes:
                added = nodes_from_dbc(self.cfg, src, table=_node_table())
                suggest_members(self.cfg, src)
                self.log(f"{len(added)} Ethernet ECUs made, one per ECU of the DBC files. Merge the ones that "
                         f"become one ECU, remove the ones that are gone (e.g. the old gateway).")
                self.changed(replan=False)
            elif suggest_members(self.cfg, src):
                self.changed(replan=False)
            self.refresh()
        self._run("Reading the DBC files", lambda: Source(cfg, log=lambda t: None), done, failed or not_read)

    # ------------------------------------------------------------------ Ethernet ECUs
    def _selected_ecus(self) -> list[str]:
        return [i for i in self.ecu_tv.selection() if self.cfg.node(i) is not None]

    def _ecu_selected(self, _e=None):
        sel = self._selected_ecus()
        if len(sel) == 1 and sel[0] != self.cfg.target:
            self.cfg.target = sel[0]
            self.changed()

    def _ecu_double(self, event):
        item = self.ecu_tv.identify_row(event.y)
        col = self.ecu_tv.identify_column(event.x)
        node = self.cfg.node(item) if item else None
        if node is None:
            return
        if col == "#5":
            self.pick_nodes(node.name)
            return
        key = {"#1": "name", "#2": "instance", "#3": "ip", "#4": "port"}.get(col)
        if key:
            value = getattr(node, key)
            _edit_cell(self.ecu_tv, item, col, "" if value is None else str(value),
                       lambda text: self._set_ecu(node, key, text))

    def _set_ecu(self, node: EthDbNode, key: str, text: str):
        if key == "name":
            if text == node.name:
                return
            if not NAME_RE.fullmatch(text):
                messagebox.showerror(TITLE, "A name starts with a letter and has letters, digits and _ only.",
                                     parent=self.win)
                return
            if self.cfg.node(text):
                messagebox.showerror(TITLE, f"There is already an ECU {text}.", parent=self.win)
                return
            self._rename(node.name, text)
            node.name = text
            self._take_table_values(node)
        elif key == "instance":
            if text and not NAME_RE.fullmatch(text):
                messagebox.showerror(TITLE, "A name starts with a letter and has letters, digits and _ only.",
                                     parent=self.win)
                return
            node.instance = "" if text == node.name else text
        elif key == "port":
            if text and not text.isdigit():
                messagebox.showerror(TITLE, "The port is a number.", parent=self.win)
                return
            node.port = int(text) if text else None
        else:
            node.ip = text
        self.changed()
        self.refresh()

    def _rename(self, old: str, new: str):
        self.cfg.rename_ecu(old, new)

    def _take_table_values(self, node: EthDbNode):
        """IPv4 / MAC / port base of a renamed ECU from the user's Ethernet nodes table, when it has that name."""
        if from_table(node, _node_table()):
            self.log(f"{node.name}: IPv4 {node.ip}, port {node.port}, MAC {node.mac or '-'} from your Ethernet nodes "
                     f"table (gateway generator).")

    def rename_selected(self):
        sel = self._selected_ecus()
        if len(sel) != 1:
            return
        node = self.cfg.node(sel[0])
        name = simpledialog.askstring(TITLE, f"New name of {node.name} (the name in the network; the name in its "
                                             f"DaVinci project is the ECU instance column):",
                                      initialvalue=node.name, parent=self.win)
        if name:
            self._set_ecu(node, "name", name.strip())

    def pick_nodes(self, ecu: str):
        if self.src is None:
            return
        info = self.src.node_info()
        rows = [(n, dbc_ecu(self.src, n), ", ".join(info[n]["buses"]), self.cfg.members.get(n, ""))
                for n in self.src.nodes]
        d = NodePicker(self.win, ecu, rows, set(self.cfg.members_of(ecu)))
        self.win.wait_window(d)
        if d.result is None:
            return
        for n in self.cfg.members_of(ecu):
            if n not in d.result:
                del self.cfg.members[n]
        for n in d.result:
            self.cfg.members[n] = ecu
        self.changed()
        self.refresh()

    def merge(self):
        sel = self._selected_ecus()
        if len(sel) < 2:
            messagebox.showinfo(TITLE, "Select the ECUs that become one ECU (Ctrl+click), then Merge.",
                                parent=self.win)
            return
        name = simpledialog.askstring(TITLE, f"{', '.join(sel)} become one Ethernet ECU.\nName of the new ECU:",
                                      initialvalue=sel[0], parent=self.win)
        if not name:
            return
        name = name.strip()
        if not NAME_RE.fullmatch(name):
            messagebox.showerror(TITLE, "A name starts with a letter and has letters, digits and _ only.",
                                 parent=self.win)
            return
        if self.cfg.node(name) is not None and name not in sel:
            messagebox.showerror(TITLE, f"There is already an ECU {name}.", parent=self.win)
            return
        keep = self.cfg.node(sel[0])
        for other in sel[1:]:
            self._rename(other, sel[0])
            self.cfg.nodes.remove(self.cfg.node(other))
        if name != keep.name:
            self._rename(keep.name, name)
            keep.name = name
            self._take_table_values(keep)
        self.cfg.target = name
        self.log(f"{', '.join(sel)} merged into {name} ({len(self.cfg.members_of(name))} DBC nodes).")
        self.changed()
        self.ecu_tv.selection_set(())
        self.refresh()

    def remove_ecu(self):
        sel = self._selected_ecus()
        if not sel or not messagebox.askyesno(
                TITLE, f"Remove {', '.join(sel)}? Its DBC nodes are then not on Ethernet (their messages are "
                       f"not sent / received).", parent=self.win):
            return
        for name in sel:
            self.cfg.forget_ecu(name)
        self.changed()
        self.refresh()

    def add_ecu(self):
        name = simpledialog.askstring(TITLE, "Name of the new Ethernet ECU:", parent=self.win)
        if not name or not NAME_RE.fullmatch(name.strip()) or self.cfg.node(name.strip()):
            return
        node = EthDbNode(name.strip())
        table = _node_table()
        if from_table(node, table):
            self.log(f"{node.name}: IPv4 / port / MAC from your Ethernet nodes table (gateway generator).")
        else:
            node.ip, node.mac, node.port = next_address(self.cfg, table)
        self.cfg.nodes.append(node)
        self.changed()
        self.refresh()

    def _ecu_menu(self, event):
        item = self.ecu_tv.identify_row(event.y)
        if item and item not in self.ecu_tv.selection():
            self.ecu_tv.selection_set(item)
        m = tk.Menu(self.win, tearoff=False)
        m.add_command(label="Rename…", command=self.rename_selected)
        m.add_command(label="Merge selected", command=self.merge)
        m.add_command(label="Remove selected", command=self.remove_ecu)
        m.add_command(label="Add an ECU…", command=self.add_ecu)
        m.add_separator()
        m.add_command(label="Generate every ECU", command=lambda: self.generate(every=True))
        m.tk_popup(event.x_root, event.y_root)

    # ------------------------------------------------------------------ messages
    def replan(self):
        self.plan = None
        if self.src is not None and self.cfg.target:
            try:
                self.plan = make_plan(self.cfg, self.src, self.cfg.target)
            except Exception as exc:        # shown in the log
                self.log("[ERROR] " + _first_line(exc), "error")
        self.show_messages()

    def _row(self, iid):
        if self.plan is None:
            return None
        return next((r for r in self.plan.rows if r.name == iid), None)

    def switch(self, rows, on: bool):
        rows = [r for r in rows if r is not None and not r.blocked]
        if not rows:
            return
        for r in rows:
            self.cfg.set_enabled(r.key, on)
            if on and r.direction == TX:
                for x in [k for k in self.cfg.disabled if k.startswith(r.name + "@")]:
                    self.cfg.set_enabled(x, True)
            if on and r.direction == RX:
                self.cfg.set_enabled(r.name, True)
        self.changed()

    def toggle_selected(self):
        rows = [self._row(i) for i in self.msg_tv.selection()]
        rows = [r for r in rows if r is not None and not r.blocked]
        if rows:
            self.switch(rows, not rows[0].enabled)

    def _msg_click(self, event):
        if self.msg_tv.identify_region(event.x, event.y) != "cell" or self.msg_tv.identify_column(event.x) != "#1":
            return
        r = self._row(self.msg_tv.identify_row(event.y))
        if r is not None:
            self.switch([r], not r.enabled)

    def _msg_double(self, event):
        item = self.msg_tv.identify_row(event.y)
        col = self.msg_tv.identify_column(event.x)
        r = self._row(item)
        if r is None or col == "#1":
            return
        if col == "#4":
            self.pick_sender(r)
            return
        if col == "#5":
            self.pick_receivers(r)
            return
        if r.blocked:
            return
        if col == "#10":
            cur = self.cfg.header_ids.get(r.name)
            _edit_cell(self.msg_tv, item, col, "" if cur is None else f"0x{cur:X}",
                       lambda text: self.set_header(r, text))
        elif col == "#11" and r.direction == TX and r.eth_send:
            self.set_eth_send([r], "immediate" if r.eth_send == "collect" else "collect")
        else:
            self.switch([r], not r.enabled)

    def _peer_rows(self, ecus, dbc) -> list[tuple[str, str, str, str]]:
        return [(n.name, n.ip, str(n.port or ""), "DBC" if n.name in dbc else "") for n in ecus]

    def pick_receivers(self, r):
        """Tick the ECUs that receive message r (the whole network: the sender sends it to each of them, 1:N)."""
        if r.fixed:
            self.log(f"{r.name}: {r.fixed}; it cannot be sent as a signal PDU.", "warning")
            return
        c = self.cfg
        _r_from, r_to = c.route(r.name)
        dbc = set(r.dbc_receivers) - {r.sender}
        chosen = set(r_to or dbc) - {r.sender}
        rows = self._peer_rows([n for n in c.nodes if n.name != r.sender], dbc)
        if not rows:
            self.log("There is no other Ethernet ECU: add one (right-click the ECU list).", "warning")
            return
        d = PeerPicker(self.win, r.name, True, rows, chosen, r.sender)
        self.win.wait_window(d)
        if d.result is None:
            return
        to = sorted(d.result)
        c.set_route(r.name, receivers=[] if set(to) == dbc else to)
        for e in to:                            # a ticked ECU receives it
            c.set_enabled(f"{r.name}@{e}", True)
        text = ", ".join(c.route(r.name)[1]) or "as in the DBC"
        self.log(f"{r.name} is received by: {text} (generate the sending and the receiving ECUs).")
        self.changed()

    def pick_sender(self, r):
        """Click the ECU that sends message r."""
        if r.fixed:
            self.log(f"{r.name}: {r.fixed}; it cannot be sent as a signal PDU.", "warning")
            return
        c = self.cfg
        r_from, _r_to = c.route(r.name)
        chosen = {r_from or r.sender} - {""}
        rows = self._peer_rows(list(c.nodes), set(r.senders))
        d = PeerPicker(self.win, r.name, False, rows, chosen, r.sender)
        self.win.wait_window(d)
        if d.result is None:
            return
        sender = next(iter(d.result), "")
        dbc_sender = r.senders[0] if len(r.senders) == 1 else ""
        c.set_route(r.name, sender="" if sender == dbc_sender else sender)
        text = c.route(r.name)[0] or "as in the DBC"
        self.log(f"{r.name} is sent by: {text} (generate the sending and the receiving ECUs).")
        self.changed()

    def set_eth_send(self, rows, mode: str):
        """PDU collection of messages the ECU sends: "collect", "immediate" or "" (automatic: by the mode)."""
        rows = [r for r in rows if r is not None and r.direction == TX and not r.blocked]
        if not rows:
            return
        if not self.cfg.collection.enabled:
            self.log("PDU collection is off: Options… → PDU collection.", "warning")
            return
        for r in rows:
            if mode:
                self.cfg.eth_send[r.name] = mode
            else:
                self.cfg.eth_send.pop(r.name, None)
        self.changed()

    def set_header(self, r, text: str):
        if not text:
            if self.cfg.header_ids.pop(r.name, None) is not None:
                self.changed()
            return
        try:
            v = int(text, 0)
        except ValueError:
            messagebox.showerror(TITLE, "The header id is a number (e.g. 0x1190).", parent=self.win)
            return
        if not 0 <= v <= 0xFFFFFFFF:
            messagebox.showerror(TITLE, "The header id has 32 bits.", parent=self.win)
            return
        self.cfg.header_ids[r.name] = v
        self.log(f"{r.name}: header id 0x{v:08X} (generate the sending and the receiving ECUs).")
        self.changed()

    def _msg_menu(self, event):
        item = self.msg_tv.identify_row(event.y)
        if item and item not in self.msg_tv.selection():
            self.msg_tv.selection_set(item)
        rows = [self._row(i) for i in self.msg_tv.selection()]
        m = tk.Menu(self.win, tearoff=False)
        m.add_command(label="Switch on", command=lambda: self.switch(rows, True))
        m.add_command(label="Switch off", command=lambda: self.switch(rows, False))
        if len(rows) == 1 and rows[0] is not None:
            m.add_command(label="From ECU (sender)…", command=lambda: self.pick_sender(rows[0]))
            m.add_command(label="To ECU (receivers)…", command=lambda: self.pick_receivers(rows[0]))
        if self.cfg.collection.enabled and any(r is not None and r.direction == TX for r in rows):
            m.add_separator()
            for label, mode in (("ETH send: collect", "collect"), ("ETH send: at once", "immediate"),
                                ("ETH send: automatic", "")):
                m.add_command(label=label, command=lambda x=mode: self.set_eth_send(rows, x))
        m.tk_popup(event.x_root, event.y_root)

    # ------------------------------------------------------------------ refresh
    def refresh(self):
        c = self.cfg
        self._title()
        self.dbc_list.delete(0, "end")
        for p in c.dbc_paths():
            self.dbc_list.insert("end", os.path.basename(p))
        sel = set(self.ecu_tv.selection())
        self.ecu_tv.delete(*self.ecu_tv.get_children())
        for n in c.nodes:
            self.ecu_tv.insert("", "end", iid=n.name, values=(n.name, n.instance, n.ip, n.port or "",
                                                              ", ".join(c.members_of(n.name))))
        if self.src is not None:
            rest = [n for n in self.src.nodes if not c.members.get(n)]
            if rest:
                self.ecu_tv.insert("", "end", iid="#none", values=("(not on Ethernet)", "", "", "", ", ".join(rest)),
                                   tags=("none",))
        if c.target not in {n.name for n in c.nodes}:
            c.target = next((n.name for n in c.nodes if c.members_of(n.name)), "")
        keep = [i for i in sel if self.ecu_tv.exists(i)] or ([c.target] if c.target else [])
        if keep:
            self.ecu_tv.selection_set(keep)
        self.replan()

    def show_messages(self):
        tv = self.msg_tv
        top = tv.yview()[0]
        sel = tv.selection()
        tv.delete(*tv.get_children())
        p = self.plan
        target = self.cfg.target
        self.msg_frame.configure(text=f"3  Messages of {target}" if target else "3  Messages")
        self.gen_btn.configure(text=f"Generate {target}" if target else "Generate")
        errors = "\n".join(p.errors) if p is not None else ""
        self.errors.configure(text=errors)
        if errors and not self.errors.winfo_manager():
            self.errors.pack(fill="x", before=self.hint)
        elif not errors:
            self.errors.pack_forget()
        if p is None:
            self._show_found([], target)
            self.summary.configure(text="Add the DBC files." if self.src is None else "Select an ECU.",
                                   foreground="#555555")
            self.collect.configure(text="")
            return
        flt = self.filter.get_text().strip().lower()
        hits = search(self.src, flt) if flt and self.src is not None else []
        by_signal: dict[str, list[str]] = {}            # message -> its signals that match
        for h in hits:
            if h.signal and h.signal not in by_signal.setdefault(h.message, []):
                by_signal[h.message].append(h.signal)
        shown = set()
        collecting = self.cfg.collection.enabled
        for r in p.rows:
            m = r.message
            if flt and flt not in f"{r.name} {r.bus} {m.id_text} {r.from_text} {r.to_text} {r.eth_send}".lower() \
                    and r.name not in by_signal:
                continue
            shown.add(r.name)
            note = "; ".join(x for x in [r.clash, r.reason if not r.enabled else ""] + r.notes if x)
            if flt and by_signal.get(r.name) and flt not in r.name.lower():
                note = _signals_text([self._signal_mark(r, x) for x in by_signal[r.name]]) + \
                    (f"; {note}" if note else "")
            on = NA if r.blocked else (ON if r.enabled else OFF)
            tag = "na" if r.blocked else "error" if r.clash else "" if r.enabled else "off"
            hid = "" if r.blocked else r.header_text + (" *" if r.name in self.cfg.header_ids else "")
            r_from, r_to = self.cfg.route(r.name)
            send = r.eth_send + (" *" if r.name in self.cfg.eth_send else "") if r.eth_send else \
                "by sender" if collecting and r.direction == RX and not r.blocked else ""
            tv.insert("", "end", iid=r.name, values=(on, r.direction, _with_signals(r.name, by_signal, flt),
                                                     r.from_text + (" *" if r_from else ""),
                                                     r.to_text + (" *" if r_to else ""), r.bus,
                                                     m.id_text, m.cycle_ms or "", len(m.signals), hid, send, note),
                      tags=(tag,) if tag else ())
        for i in p.internal:
            if flt and flt not in f"{i.name} {i.bus}".lower() and i.name not in by_signal:
                continue
            shown.add(i.name)
            note = (f"internal: {i.sender} -> {', '.join(i.receivers)} (connect the SWCs in {target})"
                    + ("; also sent on Ethernet" if i.on_ethernet else ""))
            if flt and by_signal.get(i.name) and flt not in i.name.lower():
                note = _signals_text(by_signal[i.name]) + "; " + note
            tv.insert("", "end", iid="int:" + i.name, values=(
                NA, "INT", _with_signals(i.name, by_signal, flt), f"{target} ({i.sender})",
                f"{target} ({', '.join(i.receivers)})", i.bus, "", "", len(i.signals), "", "", note),
                tags=("na",))
        self._show_found([h for h in hits if h.message not in shown], target)
        keep = [s for s in sel if tv.exists(s)]
        if keep:
            tv.selection_set(keep)
        tv.yview_moveto(top)
        on = [r for r in p.rows if r.enabled and not r.blocked]
        txt = (f"{sum(r.direction == RX for r in on)} RX + {sum(r.direction == TX for r in on)} TX on Ethernet, "
               f"{sum(not r.enabled and not r.blocked for r in p.rows)} off, "
               f"{sum(bool(r.blocked) for r in p.rows)} not possible, {len(p.internal)} internal")
        if flt:
            txt = f"{len(shown)} shown; " + txt
        if collecting:
            txt += f", {sum(r.eth_send == 'collect' for r in on)} TX collected"
        self.summary.configure(text=txt, foreground="#555555")
        self.collect.configure(text=collection_text(p), foreground="#2e7d32" if collecting else GRAY)

    def _signal_mark(self, r, signal: str) -> str:
        """*signal* of RX message r, marked when no DBC node of the ECU receives it (no Com signal, as in the DBC
        import)."""
        if r.direction == TX or r.whole or self.src is None:
            return signal
        got = any(n in r.members for _db, m in self.src.messages.get(r.name, []) for x in m.signals
                  if x.name == signal for n in x.receivers)
        return signal if got else f"{signal} (not received by {self.cfg.target}: no Com signal)"

    def _show_found(self, hits, target):
        """Search hits in the DBC files that are no message of the selected ECU: where they are and who sends /
        receives them (DBC node [Ethernet ECU])."""
        if not hits:
            self.found.configure(text="")
            self.found.pack_forget()
            return

        def who(nodes):
            return ", ".join(f"{n} [{self.cfg.ecu_of(n)}]" if self.cfg.ecu_of(n) else n
                             for n in nodes if n != "Vector__XXX") or "nobody"
        seen, parts = set(), []
        for h in hits:
            key = (h.message, h.signal)
            if key in seen:
                continue
            seen.add(key)
            parts.append(f"{h.message}{'.' + h.signal if h.signal else ''} ({h.bus}: {who(h.senders)} -> "
                         f"{who(h.receivers)})")
        more = f"  … +{len(parts) - 6} more" if len(parts) > 6 else ""
        self.found.configure(text=f"In the DBC, not a message of {target}: " + ";  ".join(parts[:6]) + more)
        if not self.found.winfo_manager():
            self.found.pack(fill="x", before=self.hint)

    # ------------------------------------------------------------------ generate
    def _output_dir(self) -> str | None:
        d = self.cfg.output_dir or (os.path.dirname(self.cfg.path) if self.cfg.path else "")
        if not d:
            d = filedialog.askdirectory(parent=self.win, title="Folder for the generated files")
            if not d:
                return None
            self.cfg.output_dir = d
        return d

    def use_project_eth(self):
        if not self.cfg.target:
            messagebox.showinfo(TITLE, "Select the Ethernet ECU first.", parent=self.win)
            return
        ProjectEthDialog(self.win, self.cfg, self.cfg.target)

    def generate(self, every: bool = False):
        if self.src is None:
            messagebox.showinfo(TITLE, "Add the DBC files first.", parent=self.win)
            return
        targets = [n.name for n in self.cfg.nodes if self.cfg.members_of(n.name)] if every else [self.cfg.target]
        targets = [t for t in targets if t]
        if not targets:
            messagebox.showinfo(TITLE, "Select the Ethernet ECU to generate.", parent=self.win)
            return
        out_dir = self._output_dir()
        if out_dir is None:
            return
        # the settings (on / off, header ids) are kept next to the files: every ECU must use the same
        if not self.save(None if self.cfg.path else os.path.join(out_dir, NETWORK_NAME)):
            return
        cfg, src = self.cfg, self.src

        def work():
            out = []
            for t in targets:
                plan = make_plan(cfg, src, t)
                if not plan.ok:
                    out.append((t, None, plan.errors))
                    continue
                out.append((t, generate(plan, src, os.path.join(out_dir, cfg.output_name.format(ecu=t))), []))
            return out

        def done(results):
            for t, res, errors in results:
                if res is None:
                    self.log(f"[ERROR] {t} not generated: " + " | ".join(errors), "error")
                    continue
                self.log(f"{t}: {res.output}  ({len(res.rows)} PDUs on Ethernet, ECU instance {res.instance})")
                for i in res.infos:
                    self.log(f"  {i}")
                for w in res.warnings:
                    self.log(f"  [WARNING] {w}", "warning")
            self.log("In DaVinci: Input Files - remove the DBC files, add the file of the ECU (communication "
                     "system extract, ECU instance as written above), Update. The project has its own Ethernet "
                     "controller: then 'Use project Ethernet…' (no second Eth controller).")
        self._run(f"Generating {', '.join(targets)}", work, done)


def open_ethdb(master: tk.Misc | None = None, path: str | None = None):
    """Open the window in a Toplevel of *master* or in its own root window."""
    from ...gui.startup import bring_to_front, show_main_window
    if master is None:
        root = tk.Tk()
        init_style(root)
        root.ethdb = EthDbWindow(root, path)
        show_main_window(root, TITLE, None, "1500x900")
        return root
    top = tk.Toplevel(master)
    top.geometry("1500x900")
    top.ethdb = EthDbWindow(top, path)
    bring_to_front(top)
    return top


def main(path: str | None = None):
    root = open_ethdb(None, path)
    root.mainloop()


__all__ = ["EthDbWindow", "open_ethdb", "main"]
