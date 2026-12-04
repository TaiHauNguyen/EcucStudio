"""ETH database generator (gateway/ethdb): DBC messages of merged nodes as Com PDUs on Ethernet.

The converter output of the two fixture DBC files is stored (fixtures/ethdb_vlc.arxml), so these tests run without
the Vector DBC converter; the last test runs the converter when it is installed.
"""
import copy
import csv
import os
import shutil
import tempfile
import unittest
from unittest import mock

from lxml import etree

from ecucstudio.gateway.base import Base
from ecucstudio.gateway.ethdb import EthDbConfig, EthDbNode, generate, make_plan
from ecucstudio.gateway.ethdb import vlc
from ecucstudio.gateway import dbcread
from ecucstudio.gateway.ethdb.planner import (RX, TX, Source, collection_text, nodes_from_dbc, prune,
                                              suggest_members)

try:
    import cantools  # noqa: F401
    HAVE_CANTOOLS = True
except ImportError:
    HAVE_CANTOOLS = False

NS = "{http://autosar.org/schema/r4.0}"
HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures")
NETWORK = os.path.join(FX, "ethdb_network.json")
VLC_OUT = os.path.join(FX, "ethdb_vlc.arxml")
ECUS = ("BodyCtrl", "ChassisCtrl", "SeatCtrl")


def _cfg() -> EthDbConfig:
    return EthDbConfig.load(NETWORK)


def _canon(el) -> bytes:
    e = copy.deepcopy(el)
    for x in e.iter():
        x.attrib.pop("UUID", None)
        if x.text is not None and not x.text.strip():
            x.text = None
        x.tail = None
    return etree.tostring(e)


class ConfigTest(unittest.TestCase):
    def test_roundtrip(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        cfg.set_enabled("DoorEvent", False)
        cfg.set_enabled("BrakeAux@BodyCtrl", False)
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "sub", "net.json")
            os.makedirs(os.path.dirname(p))
            cfg.path = p
            cfg.dbcs = _cfg().dbc_paths()
            cfg.save()
            again = EthDbConfig.load(p)
            self.assertEqual(again.header_ids, {"SteerAngle": 0x1190})
            self.assertEqual(sorted(again.disabled), ["BrakeAux@BodyCtrl", "DoorEvent"])
            self.assertEqual([os.path.normcase(x) for x in again.dbc_paths()],
                             [os.path.normcase(x) for x in _cfg().dbc_paths()])
            self.assertEqual([n.name for n in again.nodes], [n.name for n in cfg.nodes])
            self.assertEqual(again.members, cfg.members)
            self.assertEqual(again.vlan, 10)
            self.assertEqual(again.channel_name(), "VLAN10")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_disabled_keys(self):
        cfg = _cfg()
        cfg.set_enabled("DoorEvent", False)
        cfg.set_enabled("BrakeAux@BodyCtrl", False)
        self.assertTrue(cfg.is_disabled("DoorEvent"))
        self.assertTrue(cfg.is_disabled("DoorEvent", "SeatCtrl"))      # off for every receiver
        self.assertFalse(cfg.is_disabled("BrakeAux"))
        self.assertTrue(cfg.is_disabled("BrakeAux", "BodyCtrl"))
        self.assertFalse(cfg.is_disabled("BrakeAux", "SeatCtrl"))
        cfg.set_enabled("DoorEvent", True)
        self.assertFalse(cfg.is_disabled("DoorEvent"))

    def test_dbc_sanitize(self):
        # CANdb++ keeps signals of no frame in the pseudo message VECTOR__INDEPENDENT_SIG_MSG (0xC0000000); some
        # cantools versions refuse its VAL_ entries ("unused VAL_ entries in DBC")
        from ecucstudio.gateway import dbcread
        with open(os.path.join(FX, "ethdb_body.dbc"), encoding="latin-1") as fh:
            clean = fh.read()
        self.assertEqual(dbcread.sanitize(clean), clean)
        text = clean.replace("BA_DEF_ BO_", 'BO_ 3221225472 VECTOR__INDEPENDENT_SIG_MSG: 0 Vector__XXX\n'
                             ' SG_ Loose : 0|8@1+ (1,0) [0|255] "" Vector__XXX\n\nBA_DEF_ BO_', 1)
        text += ('VAL_ 3221225472 Loose 1 "One" 0 "Zero" ;\nCM_ SG_ 3221225472 Loose "a; b\nnext line";\n'
                 'BA_ "GenSigStartValue" SG_ 3221225472 Loose 3;\nVAL_ 999 Nope 1 "x" ;\nVAL_ 512 NoSig 1 "x" ;\n')
        out = dbcread.sanitize(text)
        for gone in ("3221225472", "Loose", "next line", "VAL_ 999", "VAL_ 512 NoSig"):
            self.assertNotIn(gone, out)
        self.assertIn('VAL_ 512 DoorOpen 1 "Open" 0 "Closed" ;', out)

    def test_vlc_messages(self):
        text = ("Converting ...\n[warning] DBC attribute X not defined\n  ==> Use X='1'\n"
                "[error] cannot read Y.dbc\nDone\n")
        self.assertEqual(vlc._messages(text), ["[warning] DBC attribute X not defined ==> Use X='1'",
                                               "[error] cannot read Y.dbc"])


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class PlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = Source(_cfg(), VLC_OUT)

    def rows(self, cfg, target="BodyCtrl"):
        plan = make_plan(cfg, self.src, target)
        return plan, {r.name: r for r in plan.rows}

    def test_classification(self):
        plan, rows = self.rows(_cfg())
        tx = {n for n, r in rows.items() if r.direction == TX}
        rx = {n for n, r in rows.items() if r.direction == RX}
        self.assertEqual(tx, {"DoorStatus", "DoorEvent", "DoorExt", "DoorMixed", "LampStatus", "LightFd",
                              "DoorDebug", "NmDoor"})
        self.assertEqual(rx, {"BrakeAux", "BrakeInfo", "SteerAngle", "VehicleSpeed", "DiagReqDoor", "SeatMux"})
        blocked = {n for n, r in rows.items() if r.blocked}
        self.assertEqual(blocked, {"DoorDebug", "NmDoor", "DiagReqDoor", "SeatMux"})
        self.assertIn("NM", rows["NmDoor"].reason)
        self.assertIn("multiplexed", rows["SeatMux"].reason)
        self.assertIn("no receiver", rows["DoorDebug"].reason)
        # BrakeInfo is on both buses (gateway copy): received once, from the bus of its sender
        self.assertEqual(rows["BrakeInfo"].bus, "Chassis")
        self.assertEqual(rows["BrakeInfo"].peers, ["ChassisCtrl"])
        self.assertEqual(rows["DoorStatus"].peers, ["SeatCtrl"])
        # sender and receiver in the merged ECU: listed, not on Ethernet
        internal = {i.name: i for i in plan.internal}
        self.assertEqual(set(internal), {"DoorStatus", "LightCmd"})
        self.assertTrue(internal["DoorStatus"].on_ethernet)
        self.assertFalse(internal["LightCmd"].on_ethernet)
        self.assertNotIn("LightCmd", rows)

    def test_header_clash(self):
        plan, rows = self.rows(_cfg())
        self.assertFalse(plan.ok)
        self.assertTrue(rows["BrakeAux"].clash and rows["SteerAngle"].clash)
        self.assertTrue(any("0x00000190" in e for e in plan.errors))
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        plan, rows = self.rows(cfg)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(rows["SteerAngle"].header_id, 0x1190)
        cfg = _cfg()
        cfg.set_enabled("SteerAngle@BodyCtrl", False)        # only BodyCtrl does not receive it
        plan, rows = self.rows(cfg)
        self.assertTrue(plan.ok, plan.errors)
        self.assertFalse(rows["SteerAngle"].enabled)
        _plan, crows = self.rows(cfg, "ChassisCtrl")
        self.assertEqual(crows["SteerAngle"].peers, ["SeatCtrl"])

    def test_switch_off_tx(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        cfg.set_enabled("DoorEvent", False)
        _plan, rows = self.rows(cfg)
        self.assertFalse(rows["DoorEvent"].enabled)
        _plan, srows = self.rows(cfg, "SeatCtrl")
        self.assertFalse(srows["DoorEvent"].enabled)          # the receiver does not expect it either

    def test_missing_address(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        cfg.node("SeatCtrl").ip = ""
        plan, _rows = self.rows(cfg)
        self.assertFalse(plan.ok)
        self.assertTrue(any("SeatCtrl" in e for e in plan.errors))

    def test_converter_ecu_names(self):
        conv = self.src.conv
        self.assertIn("DoorUnit", conv.ecu_names)
        self.assertEqual(conv.node_ecu("Door", self.src.dbs), "DoorUnit")     # attribute "Door_Unit"
        self.assertEqual(conv.node_ecu("Lamp", self.src.dbs), "Lamp")

    def test_search(self):
        from ecucstudio.gateway.ethdb.planner import search
        self.assertEqual(search(self.src, "  "), [])
        hits = search(self.src, "anglesp")                  # signal, case ignored
        self.assertEqual([(h.message, h.signal, h.bus, h.senders, h.receivers) for h in hits],
                         [("SteerAngle", "AngleSpeed", "Chassis", ["Steer"], ["Susp"])])
        hits = search(self.src, "counter")                  # same signal name in two messages, BrakeInfo on 2 buses
        self.assertEqual(sorted((h.message, h.bus) for h in hits),
                         [("BrakeInfo", "Body"), ("BrakeInfo", "Chassis"), ("DoorStatus", "Body")])
        hits = search(self.src, "LampSt")                   # message name
        self.assertEqual([(h.message, h.signal) for h in hits], [("LampStatus", "")])

    def test_one_file_per_bus(self):
        # a new version of a DBC file has the same DBName: the converter would fail ("CAN cluster ... exists")
        self.assertEqual(dbcread.bus_name(os.path.join(FX, "ethdb_body.dbc")), "Body")
        with tempfile.TemporaryDirectory() as d:
            new = os.path.join(d, "ethdb_body_merged.dbc")
            shutil.copy(os.path.join(FX, "ethdb_body.dbc"), new)
            cfg = _cfg()
            cfg.dbcs = cfg.dbc_paths() + [new]
            with self.assertRaises(ValueError) as e:
                Source(cfg, VLC_OUT)
            self.assertIn("ethdb_body.dbc and ethdb_body_merged.dbc are both the bus Body", str(e.exception))

    def test_prune(self):
        cfg = _cfg()
        cfg.members["Gone"] = "BodyCtrl"
        cfg.disabled = ["DoorStatus", "OldMsg", "OldMsg@SeatCtrl", "LightCmd@SeatCtrl"]
        cfg.header_ids = {"DoorStatus": 7, "OldMsg": 8}
        cfg.routes = {"OldMsg": {"from": "BodyCtrl", "to": ["SeatCtrl"]}}
        cfg.eth_send = {"OldMsg": "immediate", "LightCmd": "collect"}
        gone, n = prune(cfg, self.src)
        self.assertEqual((gone, n), (["Gone"], 5))
        self.assertNotIn("Gone", cfg.members)
        self.assertIn("Door", cfg.members)
        self.assertEqual(cfg.disabled, ["DoorStatus", "LightCmd@SeatCtrl"])
        self.assertEqual((cfg.header_ids, cfg.routes, cfg.eth_send), ({"DoorStatus": 7}, {}, {"LightCmd": "collect"}))
        self.assertEqual(prune(cfg, self.src), ([], 0))

    def test_suggestions(self):
        cfg = _cfg()
        cfg.members = {}
        cfg.nodes = [EthDbNode("Door", "192.168.10.20", "", 50100)]
        n = suggest_members(cfg, self.src)
        self.assertEqual(n, 1)
        self.assertEqual(cfg.members, {"Door": "Door"})
        added = nodes_from_dbc(cfg, self.src, {"Gw"})
        self.assertNotIn("Gw", added)
        self.assertIn("Brake", added)
        ips = [x.ip for x in cfg.nodes]
        self.assertEqual(len(ips), len(set(ips)))
        ports = [x.port for x in cfg.nodes]
        self.assertEqual(len(ports), len(set(ports)))
        self.assertTrue(all(x.mac.startswith("02:00:") for x in cfg.nodes[1:]))


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class GenerateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.cfg = _cfg()
        cls.cfg.header_ids["SteerAngle"] = 0x1190
        cls.src = Source(cls.cfg, VLC_OUT)
        cls.conv = Base(VLC_OUT)
        cls.out = {}
        for ecu in ECUS:
            plan = make_plan(cls.cfg, cls.src, ecu)
            assert plan.ok, plan.errors
            cls.out[ecu] = (plan, generate(plan, cls.src, os.path.join(cls.tmp, ecu + ".arxml")))
        cls.base = {ecu: Base(res.output) for ecu, (_p, res) in cls.out.items()}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_pdus_have_converter_names_and_content(self):
        b = self.base["BodyCtrl"]
        self.assertEqual(sorted(p.rsplit("/", 1)[1] for p in b.of_type("I-SIGNAL-I-PDU")),
                         ["BrakeAux_oBody", "BrakeInfo_oChassis", "DoorEvent_oBody", "DoorExt_oBody",
                          "DoorMixed_oBody", "DoorStatus_oBody", "LampStatus_oChassis", "LightFd_oBody",
                          "SteerAngle_oChassis", "VehicleSpeed_oChassis"])
        # the elements the SWCs and Com see are copied unchanged from the DBC import
        for ecu, b in self.base.items():
            for tag in ("I-SIGNAL-I-PDU", "I-SIGNAL", "SYSTEM-SIGNAL", "COMPU-METHOD", "DATA-CONSTR"):
                paths = b.of_type(tag)
                self.assertTrue(paths, tag)
                for p in paths:
                    self.assertIn(p, self.conv.by_path, p)
                    self.assertEqual(_canon(b.el(p)), _canon(self.conv.el(p)), f"{ecu}: {p}")

    def test_signal_ports_of_the_ecus_nodes(self):
        # SteerAngle: Angle is received by Lamp (BodyCtrl) and Susp (SeatCtrl), AngleSpeed only by Susp. The PDU is
        # copied whole; only signals a node of the ECU receives get the ECU's port (DaVinci makes Com signals for
        # those only, as in the DBC import)
        def ported(b, msg):
            out = {}
            for st in b.of_type("I-SIGNAL-TRIGGERING"):
                if st.endswith("_o" + msg):
                    out[st.rsplit("/", 1)[1]] = b.el(st).find(f"{NS}I-SIGNAL-PORT-REFS") is not None
            return out

        body, seat = self.base["BodyCtrl"], self.base["SeatCtrl"]
        self.assertEqual(ported(body, "SteerAngle"), {"ST_Angle_oSteerAngle": True, "ST_AngleSpeed_oSteerAngle": False})
        self.assertEqual(ported(seat, "SteerAngle"), {"ST_Angle_oSteerAngle": True, "ST_AngleSpeed_oSteerAngle": True})
        # BrakeInfo comes from Chassis, where only Lamp (BodyCtrl) receives BrakePressure; Door (BodyCtrl, ECU
        # attribute "Door_Unit" -> converter ECU DoorUnit) receives the other signals on the Body copy: all ported
        self.assertTrue(all(ported(body, "BrakeInfo").values()))
        self.assertEqual(len(ported(body, "BrakeInfo")), 3)
        # TX: the sender's ports for every signal
        self.assertTrue(all(ported(self.base["ChassisCtrl"], "SteerAngle").values()))

    def test_no_dangling_refs_no_uuid(self):
        for ecu, b in self.base.items():
            for e in b.root.iter():
                if not isinstance(e.tag, str):
                    continue
                self.assertNotIn("UUID", e.attrib, ecu)
                if e.get("DEST") and e.text and e.text.startswith("/"):
                    self.assertIn(e.text.strip(), b.by_path, f"{ecu}: {e.tag} -> {e.text}")

    def test_system_like_converter(self):
        for ecu, b in self.base.items():
            self.assertEqual(b.of_type("SYSTEM"), ["/VehicleProject/System"])
            self.assertIsNone(b.el("/VehicleProject/System").find(f"{NS}CATEGORY"))
            self.assertIn(f"/Topology/HardwareComponents/{ecu}", b.by_path)

    def test_header_ids_match_between_ecus(self):
        def ids(ecu):
            b = self.base[ecu]
            return {p.rsplit("/", 1)[1]: int(b.el(p).findtext(f"{NS}HEADER-ID"))
                    for p in b.of_type("SO-CON-I-PDU-IDENTIFIER")}
        body, chassis, seat = ids("BodyCtrl"), ids("ChassisCtrl"), ids("SeatCtrl")
        self.assertEqual(body["PT_DoorStatus_Tx"], seat["PT_DoorStatus_Rx"])
        self.assertEqual(body["PT_DoorExt_Tx"], 0x19000010)
        self.assertEqual(chassis["PT_SteerAngle_Tx"], 0x1190)
        self.assertEqual(body["PT_SteerAngle_Rx"], 0x1190)
        self.assertEqual(seat["PT_SteerAngle_Rx"], 0x1190)
        self.assertEqual(body["PT_LampStatus_Tx"], chassis["PT_LampStatus_Rx"])

    def test_one_connection_per_peer(self):
        b = self.base["BodyCtrl"]
        self.assertEqual(sorted(p.rsplit("/", 1)[1] for p in b.of_type("STATIC-SOCKET-CONNECTION")),
                         ["SC_BodyCtrl_ChassisCtrl", "SC_BodyCtrl_SeatCtrl"])
        self.assertEqual(sorted(p.rsplit("/", 1)[1] for p in b.of_type("I-SIGNAL-I-PDU-GROUP")),
                         ["BodyCtrl_oBody_Rx", "BodyCtrl_oBody_Tx", "BodyCtrl_oChassis_Rx", "BodyCtrl_oChassis_Tx"])

    def test_lists(self):
        _plan, res = self.out["BodyCtrl"]
        self.assertEqual(len(res.files), 2)
        with open(res.files[1], encoding="utf-8-sig", newline="") as fh:
            internal = list(csv.reader(fh, delimiter=";"))
        self.assertEqual(sorted(r[0] for r in internal[1:]), ["DoorStatus", "LightCmd"])

    def test_without_system(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        cfg.system = False
        res = generate(make_plan(cfg, self.src, "SeatCtrl"), self.src, os.path.join(self.tmp, "nosys.arxml"))
        self.assertEqual(Base(res.output).of_type("SYSTEM"), [])


def _routed_cfg() -> EthDbConfig:
    """Central has no DBC node (like an HPC): it receives DoorDebug (the DBC names only Gw, which is in no Ethernet
    ECU) and sends VehicleSpeed in place of ChassisCtrl."""
    cfg = _cfg()
    cfg.header_ids["SteerAngle"] = 0x1190
    cfg.set_route("DoorDebug", receivers=["Central"])
    cfg.set_route("VehicleSpeed", sender="Central")
    return cfg


class RouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = Source(_cfg(), VLC_OUT)

    def rows(self, cfg, target):
        plan = make_plan(cfg, self.src, target)
        return plan, {r.name: r for r in plan.rows}

    def test_config(self):
        cfg = _cfg()
        cfg.set_route("DoorDebug", receivers=["SeatCtrl", "Central", "Central"])
        cfg.set_route("VehicleSpeed", sender="Central")
        self.assertEqual(cfg.route("DoorDebug"), ("", ["Central", "SeatCtrl"]))
        self.assertEqual(cfg.route("VehicleSpeed"), ("Central", []))
        self.assertEqual(cfg.route("LampStatus"), ("", []))
        tmp = tempfile.mkdtemp()
        try:
            cfg.save(os.path.join(tmp, "net.json"))
            again = EthDbConfig.load(cfg.path)
            self.assertEqual(again.routes, cfg.routes)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        cfg.rename_ecu("Central", "Hpc")
        self.assertEqual(cfg.route("DoorDebug"), ("", ["Hpc", "SeatCtrl"]))
        self.assertEqual(cfg.route("VehicleSpeed"), ("Hpc", []))
        cfg.forget_ecu("Hpc")
        self.assertEqual(cfg.routes, {"DoorDebug": {"to": ["SeatCtrl"]}})
        cfg.set_route("DoorDebug", receivers=[])
        self.assertEqual(cfg.routes, {})

    def test_receivers_by_hand(self):
        cfg = _routed_cfg()
        plan, rows = self.rows(cfg, "BodyCtrl")
        r = rows["DoorDebug"]
        self.assertFalse(r.blocked, r.reason)
        self.assertTrue(r.enabled and r.routed)
        self.assertEqual(r.peers, ["Central"])
        self.assertIn("receivers chosen by hand (DBC: none)", r.notes)
        self.assertFalse(r.whole)                    # Door (BodyCtrl) sends it: its own ports
        # Central has no DBC node: it receives every signal of it
        plan, crows = self.rows(cfg, "Central")
        self.assertTrue(plan.ok, plan.errors)
        c = crows["DoorDebug"]
        self.assertEqual((c.direction, c.peers, c.whole, c.routed), (RX, ["BodyCtrl"], True, True))

    def test_sender_by_hand(self):
        cfg = _routed_cfg()
        _plan, rows = self.rows(cfg, "BodyCtrl")
        r = rows["VehicleSpeed"]
        self.assertEqual((r.direction, r.peers, r.routed), (RX, ["Central"], True))
        self.assertIn("sender chosen by hand (DBC: ChassisCtrl)", r.notes)
        _plan, crows = self.rows(cfg, "Central")
        self.assertEqual((crows["VehicleSpeed"].direction, crows["VehicleSpeed"].peers), (TX, ["BodyCtrl"]))
        _plan, chrows = self.rows(cfg, "ChassisCtrl")
        self.assertNotIn("VehicleSpeed", chrows)      # ChassisCtrl no longer sends it

    def test_message_itself_blocked(self):
        cfg = _cfg()
        cfg.set_route("NmDoor", receivers=["Central"])
        cfg.set_route("Nothing", sender="Ghost")
        plan, rows = self.rows(cfg, "BodyCtrl")
        self.assertTrue(rows["NmDoor"].blocked and rows["NmDoor"].fixed)
        self.assertTrue(any("Ghost" in w for w in plan.warnings))
        # without hand choice an ECU without DBC node has nothing to do
        plan, _rows = self.rows(_cfg(), "Central")
        self.assertTrue(any("No DBC node is in Central" in e for e in plan.errors))

    @unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
    def test_generate(self):
        cfg = _routed_cfg()
        tmp = tempfile.mkdtemp()
        try:
            out = {}
            for ecu in ("BodyCtrl", "Central"):
                plan = make_plan(cfg, self.src, ecu)
                self.assertTrue(plan.ok, plan.errors)
                out[ecu] = Base(generate(plan, self.src, os.path.join(tmp, ecu + ".arxml")).output)
            central, body = out["Central"], out["BodyCtrl"]
            for b in out.values():
                for e in b.root.iter():
                    if isinstance(e.tag, str) and e.get("DEST") and e.text and e.text.startswith("/"):
                        self.assertIn(e.text.strip(), b.by_path, f"{e.tag} -> {e.text}")
            # every signal of a message Central takes part in only by hand has Central's port
            for st, direction in (("ST_Dbg_oDoorDebug", "IN"), ("ST_VehSpeed_oVehicleSpeed", "OUT")):
                el = next(central.el(p) for p in central.of_type("I-SIGNAL-TRIGGERING") if p.endswith("/" + st))
                ports = central.refs(el, "I-SIGNAL-PORT-REF")
                self.assertEqual(len(ports), 1, st)
                self.assertEqual(central.el(ports[0]).findtext(f"{NS}COMMUNICATION-DIRECTION"), direction)
            self.assertEqual(sorted(p.rsplit("/", 1)[1] for p in central.of_type("STATIC-SOCKET-CONNECTION")),
                             ["SC_Central_BodyCtrl"])

            def ids(b):
                return {p.rsplit("/", 1)[1]: int(b.el(p).findtext(f"{NS}HEADER-ID"))
                        for p in b.of_type("SO-CON-I-PDU-IDENTIFIER")}
            self.assertEqual(ids(body)["PT_DoorDebug_Tx"], ids(central)["PT_DoorDebug_Rx"])
            self.assertEqual(ids(central)["PT_VehicleSpeed_Tx"], ids(body)["PT_VehicleSpeed_Rx"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FromToTest(unittest.TestCase):
    """Sending / receiving ECU of every message, ECU instance name, port base and addresses as in the gateway
    generator, PDU collection."""

    @classmethod
    def setUpClass(cls):
        cls.src = Source(_cfg(), VLC_OUT)

    def rows(self, cfg, target):
        plan = make_plan(cfg, self.src, target)
        return plan, {r.name: r for r in plan.rows}

    def test_from_to(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        _plan, rows = self.rows(cfg, "BodyCtrl")
        self.assertEqual((rows["SteerAngle"].from_text, rows["SteerAngle"].to_text),
                         ("ChassisCtrl", "BodyCtrl, SeatCtrl"))
        self.assertEqual((rows["DoorStatus"].from_text, rows["DoorStatus"].to_text), ("BodyCtrl", "SeatCtrl"))
        self.assertEqual(rows["DiagReqDoor"].from_text, "Gw (not on Ethernet)")
        self.assertEqual(rows["DoorDebug"].to_text, "")
        self.assertIn("To ECU", rows["DoorDebug"].reason)
        cfg.set_enabled("SteerAngle@SeatCtrl", False)          # SeatCtrl does not receive it any more
        _plan, rows = self.rows(cfg, "BodyCtrl")
        self.assertEqual(rows["SteerAngle"].to_text, "BodyCtrl")

    def test_node_table(self):
        from ecucstudio.gateway.nodes import EthNode
        from ecucstudio.gateway.ethdb.planner import from_table, next_address
        table = [EthNode("Central", "02:00:00:00:00:01", "10.0.5.1", 41100),
                 EthNode("ZoneA", "02:00:00:00:00:02", "10.0.5.2", 41200)]
        node = EthDbNode("zonea", "192.168.10.50", "", 50010)
        self.assertTrue(from_table(node, table))
        self.assertEqual((node.ip, node.mac, node.port), ("10.0.5.2", "02:00:00:00:00:02", 41200))
        self.assertFalse(from_table(EthDbNode("ZoneA_Body"), table))    # only the same name
        cfg = EthDbConfig(nodes=[EthDbNode("A", "10.0.5.10", "", 41300)])
        ip, mac, port = next_address(cfg, table)
        self.assertEqual((ip, port), ("10.0.5.11", 41400))          # next port base: step 100
        self.assertTrue(mac.startswith("02:00:"))
        cfg = _cfg()
        cfg.members, cfg.nodes = {}, []
        added = nodes_from_dbc(cfg, self.src, {"Gw"}, table=[EthNode("Brake", "", "10.0.5.7", 41700)])
        self.assertIn("Brake", added)
        self.assertEqual((cfg.node("Brake").ip, cfg.node("Brake").port), ("10.0.5.7", 41700))
        self.assertTrue(all(n.port % 100 == 0 for n in cfg.nodes))

    def test_duplicate_ip(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        cfg.node("SeatCtrl").ip = cfg.node("BodyCtrl").ip
        plan, _rows = self.rows(cfg, "BodyCtrl")
        self.assertTrue(any("is used by BodyCtrl, SeatCtrl" in e for e in plan.errors), plan.errors)

    def test_collection_plan(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        cfg.collection.enabled, cfg.collection.mode, cfg.collection.immediate_cycle_ms = True, "cycle", 50
        cfg.eth_send["DoorEvent"] = "collect"
        plan, rows = self.rows(cfg, "BodyCtrl")
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(rows["DoorExt"].eth_send, "collect")                    # cycle 200 ms
        self.assertEqual((rows["DoorEvent"].eth_send, rows["DoorEvent"].eth_send_why), ("collect", "chosen"))
        self.assertEqual(rows["LightFd"].eth_send, "immediate")                  # cycle 50 ms <= 50 ms
        self.assertEqual(rows["BrakeInfo"].eth_send, "")                         # RX: nothing to collect
        self.assertTrue(any(i.startswith("PDU collection to SeatCtrl") for i in plan.infos), plan.infos)
        text = collection_text(plan)           # the line of the window
        self.assertIn("SoAd PDU collection of BodyCtrl", text)
        self.assertIn("to SeatCtrl", text)
        self.assertIn("collected +", text)
        self.assertIn("RX: packed by the sending ECU", text)
        cfg.collection.enabled = False
        plan, _rows = self.rows(cfg, "BodyCtrl")
        self.assertTrue(collection_text(plan).startswith("SoAd PDU collection: off"))
        cfg.collection.enabled = True
        cfg.collection.buffer = 10
        plan, _rows = self.rows(cfg, "BodyCtrl")
        self.assertTrue(any("smaller than the largest PDU" in e for e in plan.errors))

    @unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
    def test_generate_instance_and_collection(self):
        cfg = _cfg()
        cfg.header_ids["SteerAngle"] = 0x1190
        cfg.node("BodyCtrl").instance = "BodyEcu"
        cfg.collection.enabled, cfg.collection.timeout_ms, cfg.collection.buffer = True, 10, 1200
        cfg.eth_send["LampStatus"] = "immediate"
        tmp = tempfile.mkdtemp()
        try:
            res = generate(make_plan(cfg, self.src, "BodyCtrl"), self.src, os.path.join(tmp, "b.arxml"))
            b = Base(res.output)
            self.assertEqual(res.instance, "BodyEcu")
            self.assertIn("/Topology/HardwareComponents/BodyEcu", b.by_path)
            self.assertNotIn("/Topology/HardwareComponents/BodyCtrl", b.by_path)
            groups = sorted(p.rsplit("/", 1)[1] for p in b.of_type("I-SIGNAL-I-PDU-GROUP"))
            self.assertTrue(groups and all(g.startswith("BodyEcu_o") for g in groups), groups)
            socks = sorted(p.rsplit("/", 1)[1] for p in b.of_type("SOCKET-ADDRESS"))
            self.assertIn("SA_BodyCtrl", socks)                     # network name, as the peers' files have it
            for e in b.root.iter():
                if isinstance(e.tag, str) and e.get("DEST") and e.text and e.text.startswith("/"):
                    self.assertIn(e.text.strip(), b.by_path, f"{e.tag} -> {e.text}")
            sock = b.el(next(p for p in b.of_type("SOCKET-ADDRESS") if p.endswith("/SA_BodyCtrl")))
            self.assertEqual(sock.findtext(f"{NS}PDU-COLLECTION-MAX-BUFFER-SIZE"), "1200")
            self.assertEqual(float(sock.findtext(f"{NS}PDU-COLLECTION-TIMEOUT")), 0.01)
            ids = {p.rsplit("/", 1)[1]: b.el(p) for p in b.of_type("SO-CON-I-PDU-IDENTIFIER")}
            door = ids["PT_DoorExt_Tx"]
            self.assertEqual((door.findtext(f"{NS}PDU-COLLECTION-TRIGGER"),
                              door.findtext(f"{NS}PDU-COLLECTION-SEMANTICS")), ("NEVER", "QUEUED"))
            self.assertEqual(float(door.findtext(f"{NS}PDU-COLLECTION-PDU-TIMEOUT")), 0.01)
            self.assertEqual(ids["PT_LampStatus_Tx"].findtext(f"{NS}PDU-COLLECTION-TRIGGER"), "ALWAYS")
            self.assertIsNone(ids["PT_BrakeInfo_Rx"].find(f"{NS}PDU-COLLECTION-TRIGGER"))    # RX: SoAd splits
            with open(res.files[0], encoding="utf-8-sig", newline="") as fh:
                head = next(csv.reader(fh, delimiter=";"))
            self.assertIn("From ECU", head)
            self.assertIn("ETH send", head)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(HAVE_CANTOOLS and vlc.find(), "the Vector DBC converter is not installed")
class ConverterTest(unittest.TestCase):
    def test_converter_output_matches_fixture(self):
        cfg = _cfg()
        src = Source(cfg)
        b, ref = Base(src.conv.path), Base(VLC_OUT)
        for tag in ("I-SIGNAL-I-PDU", "I-SIGNAL", "SYSTEM-SIGNAL", "PDU-TRIGGERING", "I-SIGNAL-PORT"):
            self.assertEqual(sorted(b.of_type(tag)), sorted(ref.of_type(tag)), tag)

    def test_check_errors_are_not_fatal(self):
        # a node without CAN NM receives NM messages: the converter logs an error but writes its whole output
        with tempfile.TemporaryDirectory() as d, mock.patch.object(vlc, "cache_dir", lambda: os.path.join(d, "c")):
            with open(os.path.join(FX, "dbcmerge_ch1.dbc"), encoding="utf-8") as fh:
                text = fh.read()
            p = os.path.join(d, "nm.dbc")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text.replace('BA_ "NmAsrNode" BU_ Seat 1;\n', ""))
            out, notes = vlc.convert([p], vlc.find())
            self.assertTrue(os.path.isfile(out))
            self.assertIn("[error] ECU Seat without CAN NM is receiving 2 NM messages", notes)
            src = Source(EthDbConfig(dbcs=[p]))
            self.assertIn("LampToDoor", src.messages)
            self.assertTrue(src.conv.channels)


if __name__ == "__main__":
    unittest.main()
