"""Use the project's own Ethernet stack for an imported ETH database (no second Eth controller).

DaVinci derives a whole Ethernet stack from the ETH database for its ECU: Eth controller (EthCtrlConfig), EthIf
controller, EthSM network, ComM channel and user, TcpIp controller and local address, and the SoAd socket
connection group with its sockets and routes. A project that already has its Ethernet stack only needs the SoAd
part. ``apply`` removes the other derived containers the way DaVinci does when they are deleted in its GUI: the
parent gets a DV:RemovedDerivedContainer note with the name, so the next project update does not create them again.
The derived socket connection group then uses a TcpIp local address of the project (marked DV:UserDefined, so
the update keeps it).

Run it after the DaVinci project update that imported the ETH database, with the project closed in DaVinci.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ... import arxml
from ...arxml import q, text
from ...project import (CONTAINER_ORDER, CONTAINER_TAG, EcucModel, annotations, definition_ref,
                        raw_value, read_dpa, value_elements)
from ..planner import sanitize
from .config import EthDbConfig

# definition short names of the derived containers that duplicate the project's Ethernet stack
STACK = ("EthCtrlConfig", "EthIfController", "EthSMNetwork", "ComMChannel", "ComMUser", "TcpIpCtrl",
         "TcpIpLocalAddr")
GROUP = "SoAdSocketConnectionGroup"
LOCAL_REF = "SoAdSocketLocalAddressRef"
REMOVED = "DV:RemovedDerivedContainer"
USER = "DV:UserDefined"


class AdoptError(ValueError):
    pass


@dataclass
class LocalAddr:
    path: str
    name: str
    kind: str = ""          # TCPIP_UNICAST / TCPIP_MULTICAST / ...
    domain: str = ""        # TCPIP_AF_INET / TCPIP_AF_INET6
    ip: str = ""
    ctrl: str = ""          # TcpIpCtrl path
    vlan: int | None = None  # EthIfVlanId of the controller (None = untagged)

    @property
    def label(self) -> str:
        return f"{self.name} ({self.ip or self.kind or '?'})"


@dataclass
class AdoptPlan:
    ecu: str
    names: dict                                         # derived base name -> what it is
    remove: list = field(default_factory=list)          # container elements to delete
    groups: list = field(default_factory=list)          # derived SoAd socket connection groups
    addrs: list = field(default_factory=list)           # LocalAddr of the project
    local: LocalAddr | None = None
    done: list = field(default_factory=list)            # derived containers removed earlier (names)
    warnings: list = field(default_factory=list)
    infos: list = field(default_factory=list)

    def pending(self) -> bool:
        """True if apply() changes something."""
        if self.remove:
            return True
        for g in self.groups:
            r = _ref(g, LOCAL_REF)
            if r is None or self.local is None:
                return True
            if (r.findtext(q("VALUE-REF")) or "").strip() != self.local.path or USER not in annotations(r):
                return True
        return False


def _def(el) -> str:
    return definition_ref(el).rsplit("/", 1)[-1]


def _value(el, name):
    for v in value_elements(el):
        if definition_ref(v).rsplit("/", 1)[-1] == name:
            return raw_value(v)
    return None


def _ref(el, name):
    for v in value_elements(el):
        if arxml.local(v) == "ECUC-REFERENCE-VALUE" and definition_ref(v).rsplit("/", 1)[-1] == name:
            return v
    return None


def derived_names(cfg: EthDbConfig, ecu: str) -> dict:
    """Base names of the ETH database elements of *ecu* that DaVinci derives the Ethernet stack from."""
    ch = sanitize(cfg.channel_name())
    net = sanitize(ecu)
    return {f"CT_{ch}": "Eth controller", f"CN_{ch}": "Ethernet connector", f"NEP_{net}": "network endpoint",
            f"SA_{net}": "socket"}


def _derived(name: str, bases) -> bool:
    return any(re.fullmatch(re.escape(b) + r"_[0-9a-f]{8}", name or "") for b in bases)


def load_model(dpa: str) -> EcucModel:
    files = read_dpa(dpa).ecuc_files()
    if not files:
        raise AdoptError(f"No ECUC files found for {dpa}")
    return EcucModel().load(files)


def plan(model: EcucModel, cfg: EthDbConfig, ecu: str, local: str = "") -> AdoptPlan:
    """What ``apply`` changes in *model* for the ETH database of *ecu*; *local* = TcpIpLocalAddr name or path."""
    names = derived_names(cfg, ecu)
    stack_bases = [b for b in names if not b.startswith("SA_")]
    sock_bases = [b for b in names if b.startswith("SA_")]
    p = AdoptPlan(ecu=ecu, names=names)
    for path, el in model.path_index.items():
        if arxml.local(el) != CONTAINER_TAG:
            continue
        d, n = _def(el), arxml.short_name(el)
        if d in STACK and _derived(n, stack_bases):
            p.remove.append(el)
        elif d == GROUP and _derived(n, sock_bases):
            p.groups.append(el)
    # removal notes left by an earlier run (or by the user in DaVinci)
    for el in model.path_index.values():
        for lab in _removed_notes(el):
            if _derived(lab, stack_bases):
                p.done.append(lab)
    p.done = sorted(set(p.done))
    removed = {model.path_of(el) for el in p.remove}
    for el in _by_def(model, "TcpIpLocalAddr"):
        path = model.path_of(el)
        if path in removed:
            continue
        a = LocalAddr(path=path, name=arxml.short_name(el), kind=_value(el, "TcpIpAddressType") or "",
                      domain=_value(el, "TcpIpDomainType") or "")
        for sub in el.iter(q(CONTAINER_TAG)):
            if _def(sub) == "TcpIpStaticIpAddressConfig":
                a.ip = _value(sub, "TcpIpStaticIpAddress") or ""
        r = _ref(el, "TcpIpCtrlRef")
        a.ctrl = (r.findtext(q("VALUE-REF")) or "").strip() if r is not None else ""
        ctrl = model.resolve(a.ctrl)
        r = _ref(ctrl, "TcpIpEthIfCtrlRef") if ctrl is not None else None
        eif = model.resolve((r.findtext(q("VALUE-REF")) or "").strip()) if r is not None else None
        if eif is not None:
            v = _value(eif, "EthIfVlanId")
            a.vlan = int(v) if v not in (None, "") else None
        p.addrs.append(a)
    me = cfg.node(ecu)
    ip = me.ip if me else ""
    if local:
        p.local = next((a for a in p.addrs if local in (a.name, a.path)), None)
        if p.local is None:
            raise AdoptError(f"TcpIp local address '{local}' not found; the project has: "
                             + ", ".join(a.name for a in p.addrs))
    else:
        uni = [a for a in p.addrs if a.kind in ("", "TCPIP_UNICAST") and a.domain in ("", "TCPIP_AF_INET")]
        p.local = next((a for a in uni if ip and a.ip == ip), None) or (uni[0] if uni else None)
    if not p.groups:
        p.warnings.append(f"No SoAd socket group {sock_bases[0]}_<hash> in the ECUC: import the ETH database "
                          "(DaVinci project update) first")
    if p.local is None:
        p.warnings.append("The project has no IPv4 unicast TcpIp local address to use")
    else:
        if ip and p.local.ip and p.local.ip != ip:
            p.warnings.append(f"{p.local.name} has IP {p.local.ip}, the ETH database uses {ip} for {ecu}: the other "
                              "ECUs send to the address in the ETH database")
        if p.local.vlan != cfg.vlan:
            def vlan(v):
                return "none" if v is None else v
            p.warnings.append(f"The project's controller has VLAN {vlan(p.local.vlan)}, the ETH database uses "
                              f"VLAN {vlan(cfg.vlan)}")
    return p


def _by_def(model, name):
    return [el for el in model.path_index.values() if arxml.local(el) == CONTAINER_TAG and _def(el) == name]


def _removed_notes(el) -> list[str]:
    """Names in the DV:RemovedDerivedContainer notes of *el*."""
    anns = el.find(q("ANNOTATIONS"))
    if anns is None:
        return []
    return [(a.findtext(f"{q('LABEL')}/{q('L-4')}") or "").strip() for a in anns.findall(q("ANNOTATION"))
            if text(a, "ANNOTATION-ORIGIN") == REMOVED]


def _note_removed(model: EcucModel, parent, name: str):
    if name in _removed_notes(parent):
        return
    anns = parent.find(q("ANNOTATIONS"))
    if anns is None:
        anns = model._ensure_group(parent, "ANNOTATIONS", CONTAINER_ORDER)
    a = arxml.make("ANNOTATION")
    lab = arxml.sub(a, "LABEL")
    arxml.sub(lab, "L-4", name, {"L": "FOR-ALL"})
    arxml.sub(a, "ANNOTATION-ORIGIN", REMOVED)
    arxml.insert_child(anns, a)


def apply(model: EcucModel, p: AdoptPlan, save: bool = True) -> list[str]:
    """Remove the derived stack, point the socket groups to p.local; returns the saved files."""
    if p.groups and p.local is None:
        raise AdoptError("No TcpIp local address to use for the sockets")
    for el in p.remove:
        parent, name = el.getparent(), arxml.short_name(el)
        if arxml.local(parent) in ("SUB-CONTAINERS", "CONTAINERS"):
            parent = parent.getparent()
        _note_removed(model, parent, name)
        model.delete_element(el, label=f"Remove derived {name}")
        p.infos.append(f"removed {_def(el)} {name}")
    for g in p.groups:
        r = _ref(g, LOCAL_REF)
        if r is None:
            raise AdoptError(f"{arxml.short_name(g)} has no {LOCAL_REF}")
        vr = r.find(q("VALUE-REF"))
        old = (vr.text or "").strip()
        if old == p.local.path and USER in annotations(r):
            continue
        vr.text = p.local.path
        if USER not in annotations(r):
            model.set_user_defined(r, True)
        model._touch(r)
        p.infos.append(f"{arxml.short_name(g)}: local address {old.rsplit('/', 1)[-1]} -> {p.local.name}")
    model.reindex()
    return model.save(backup=True) if save else []
