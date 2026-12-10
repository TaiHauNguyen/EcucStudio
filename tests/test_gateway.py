"""CAN <-> Ethernet gateway generator (synthetic base file and DBC in tests/fixtures).

Set ECUCSTUDIO_TEST_XSD to an AUTOSAR schema (e.g. AUTOSAR_4-7-0.xsd) to also validate the output.
"""
import codecs
import collections
import json
import os
import shutil
import tempfile
import unittest

from lxml import etree

from ecucstudio.arxml import local, q
from ecucstudio.gateway import dbcread, xmlorder
from ecucstudio.gateway.base import Base
from ecucstudio.gateway.config import BusInput, EthPeer, GatewayConfig, SocketSide
from ecucstudio.gateway.planner import CAN_TO_ETH, ETH_TO_CAN, flagged_ids, make_plan
from ecucstudio.gateway.writer import generate

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.join(HERE, "fixtures", "gateway_base.arxml")
DBC = os.path.join(HERE, "fixtures", "gateway_demo.dbc")
CAN_ONLY = os.path.join(HERE, "fixtures", "gateway_base_can_only.arxml")
CHASSIS = os.path.join(HERE, "fixtures", "gateway_chassis.dbc")     # second bus: GwEcu forwards Body messages

try:
    import cantools  # noqa: F401
    HAVE_CANTOOLS = True
except ImportError:
    HAVE_CANTOOLS = False


def index(path):
    root = etree.parse(path).getroot()
    idx = {}
    stack = [(root, "")]
    while stack:
        el, p = stack.pop()
        sn = el.find(q("SHORT-NAME"))
        if sn is not None and sn.text:
            p = p + "/" + sn.text.strip()
            idx[p] = el
        for c in el:
            if isinstance(c.tag, str) and c.tag != q("SHORT-NAME"):
                stack.append((c, p))
    return root, idx


def ids(base=True) -> dict:
    """Header ids a user enters for the CAN id 0x100 of the fixture DBC: EngineData and ExtSameId (extended) both have
    it, and the base file already sends LampCmd with header id 0x100 on the same connection. One header id twice on
    one link is an error (test_plan_routes_and_header_ids); the other tests use these ids."""
    return ({"EngineData": {"header_id": "0x1000"}, "ExtSameId": {"header_id": "0x1001"}} if base
            else {"ExtSameId": {"header_id": "0x1001"}})


def config(out, **eth):
    cfg = GatewayConfig(base=BASE, output=out)
    cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", messages=ids()))
    cfg.ethernet.can_to_eth = SocketSide(local_socket="SA_GwEcu_Tx", remote_socket="SA_Tester_Rx")
    cfg.ethernet.eth_to_can = SocketSide(local_port=42001, remote_ip="10.0.10.2", remote_port=42001)
    for k, v in eth.items():
        setattr(cfg.ethernet, k, v)
    return cfg


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "network_gw.arxml")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ DBC
    def test_dbc_reader(self):
        db = dbcread.load(DBC)
        self.assertEqual(db.name, "Body")
        self.assertEqual(db.baudrate, 500000)
        rx, tx = db.node_messages("GwEcu")
        self.assertEqual({m.name for m in rx}, {"EngineData", "BrakeStatus", "DoorStatus", "ExtSameId"})
        self.assertEqual({m.name for m in tx}, {"GwCommand", "NmGwEcu"})
        m = {x.name: x for x in db.messages}
        self.assertTrue(m["BrakeStatus"].extended and m["BrakeStatus"].fd)
        self.assertEqual(m["BrakeStatus"].can_id, 0x300)
        self.assertEqual(m["EngineData"].cycle_ms, 10)
        self.assertTrue(m["NmGwEcu"].nm)
        sig = {s.name: s for s in m["BrakeStatus"].signals}
        self.assertFalse(sig["BrakePressure"].little_endian)
        self.assertEqual(sig["BrakePressure"].start, 7)

    def test_dbc_encodings(self):
        """DBC files with a UTF-8 BOM, in UTF-16 or with cp1252 characters are read like plain ones."""
        with open(DBC, "rb") as fh:
            plain = fh.read().decode("ascii")
        text = plain.replace('"degC"', '"' + chr(0xB0) + 'C"')   # degree sign: not in ASCII
        variants = {"bom.dbc": codecs.BOM_UTF8 + text.encode("utf-8"),
                    "utf16.dbc": text.encode("utf-16"),
                    "cp1252.dbc": text.encode("cp1252")}
        for name, data in variants.items():
            path = os.path.join(self.tmp, name)
            with open(path, "wb") as fh:
                fh.write(data)
            db = dbcread.load(path)
            self.assertEqual(len(db.messages), 6, name)
            self.assertEqual(db.name, "Body", name)
        bad = os.path.join(self.tmp, "bad.dbc")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("this is not a dbc file\n")
        with self.assertRaises(RuntimeError):
            dbcread.load(bad)

    # ------------------------------------------------------------------ plan
    def test_plan_routes_and_header_ids(self):
        plan = make_plan(config(self.out))
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertFalse(r["NmGwEcu"].enabled)                       # NM excluded by default
        self.assertEqual(len(plan.enabled_routes), 5)
        self.assertEqual(r["GwCommand"].direction, ETH_TO_CAN)
        self.assertEqual(r["EngineData"].direction, CAN_TO_ETH)
        # header id = CAN id padded to 32 bit; one entered by the user is kept
        self.assertEqual(r["DoorStatus"].header_id, 0x200)
        self.assertEqual(r["BrakeStatus"].header_id, 0x300)
        self.assertEqual((r["EngineData"].header_id, r["EngineData"].header_note), (0x1000, "set by user"))
        self.assertEqual(r["ExtSameId"].header_id, 0x1001)
        self.assertEqual(r["GwCommand"].header_id, 0x300)            # other link (direction): no clash
        # the bus "Body" exists in the base file: its channel and frames are reused
        self.assertEqual(plan.buses[0].channel, "/Topology/Clusters/Body_Cluster/Body")
        self.assertFalse(plan.buses[0].new_cluster)
        self.assertTrue(r["DoorStatus"].can_ft.endswith("/DoorStatus_FT"))
        self.assertTrue(r["EngineData"].can_side_new)
        self.assertTrue(plan.gateway_new)
        self.assertEqual(plan.id_set, "/Topology/Clusters/VLAN10_Ids")
        # without the entered ids the CAN id 0x100 is three times on the link GwEcu -> Tester (LampCmd of the base
        # file, EngineData, ExtSameId): an error for each message, no flag is added
        cfg = config(self.out)
        cfg.buses[0].messages = {}
        plan = make_plan(cfg)
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual(len(plan.errors), 2, plan.errors)
        for name, e in zip(("EngineData", "ExtSameId"), plan.errors):
            self.assertTrue(e.startswith(f"CAN->ETH Body/{name}: header id 0x00000100"), e)
            self.assertIn("already used by LampCmd_Eth_PT from GwEcu to SA_Tester_Rx", e)
            self.assertEqual(r[name].header_clash, e)
            self.assertEqual(r[name].header_note, "conflict: 0x00000100 used by LampCmd_Eth_PT")
        self.assertFalse(any("flag" in w for w in plan.warnings), plan.warnings)
        self.assertEqual(r["DoorStatus"].header_id, 0x200)

    def test_same_can_id_to_another_node(self):
        """CAN -> ETH: the same CAN id to another node is another link (fine); to the same node it is an error."""
        cfg = self._peers(self.out, EngineData={"eth_peers": ["Central"]}, ExtSameId={"eth_peers": ["ZoneB"]})
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual((r["EngineData"].header_id, r["ExtSameId"].header_id), (0x100, 0x100))
        generate(plan)
        cfg = self._peers(self.out, EngineData={"eth_peers": ["Central", "ZoneB"]}, ExtSameId={"eth_peers": ["ZoneB"]})
        plan = make_plan(cfg)
        self.assertEqual(len(plan.errors), 1, plan.errors)
        self.assertIn("ExtSameId: header id 0x00000100", plan.errors[0])
        self.assertIn("already used by Body/EngineData from GwEcu to ZoneB", plan.errors[0])

    def test_user_header_id_collision_is_an_error(self):
        cfg = config(self.out)
        cfg.buses[0].messages = {"EngineData": {"header_id": "0x100"}}
        plan = make_plan(cfg)
        self.assertTrue(any("0x00000100" in e for e in plan.errors), plan.errors)

    def test_collision_flag_option(self):
        """Option on: the same CAN id twice on one link gets a flag (k << 29) instead of an error; the first PDU keeps
        the CAN id. A header id set by the user is still only checked."""
        cfg = config(self.out)
        cfg.buses[0].messages = {}
        cfg.header.collision_flag = True
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual((r["EngineData"].header_id, r["ExtSameId"].header_id), (0x20000100, 0x40000100))
        self.assertEqual(r["EngineData"].header_note, "flag 1: 0x00000100 is used by LampCmd_Eth_PT")
        self.assertEqual(r["DoorStatus"].header_id, 0x200)
        self.assertTrue(any(w.startswith("2 header id(s) got a collision flag") and "Body/EngineData 0x20000100" in w
                            for w in plan.warnings), plan.warnings)
        generate(plan)
        ids = [el.text for el in index(self.out)[0].iter(q("HEADER-ID"))]
        self.assertIn(str(0x20000100), ids)
        self.assertIn(str(0x40000100), ids)
        # with bit 31 for extended ids the flags are bits 29..30
        cfg.header.extended_flag = True
        self.assertEqual(max(k for k, _ in flagged_ids(0x100, cfg.header)), 3)
        # a header id entered by the user is never changed
        cfg = config(self.out)
        cfg.buses[0].messages = {"EngineData": {"header_id": "0x100"}}
        cfg.header.collision_flag = True
        errors = make_plan(cfg).errors
        self.assertTrue(any("EngineData: header id 0x00000100 is already used" in e for e in errors), errors)

    def test_extended_flag_option(self):
        cfg = config(self.out)
        cfg.header.extended_flag = True
        del cfg.buses[0].messages["ExtSameId"]                         # bit 31: no clash with 0x100
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual(r["BrakeStatus"].header_id, 0x80000300)
        self.assertEqual(r["ExtSameId"].header_id, 0x80000100)

    def test_missing_ethernet_settings(self):
        cfg = config(self.out)
        cfg.ethernet.eth_to_can = SocketSide()
        plan = make_plan(cfg)
        self.assertTrue(any("port" in e for e in plan.errors), plan.errors)

    # ------------------------------------------------------------------ generate
    def test_generate_merges_into_base(self):
        plan = make_plan(config(self.out))
        res = generate(plan)
        self.assertTrue(os.path.isfile(res.output))
        # base file text is kept: the output only adds lines
        with open(BASE, encoding="utf-8") as fh:
            base_lines = fh.read().splitlines()
        with open(res.output, encoding="utf-8") as fh:
            out_lines = fh.read().splitlines()
        it = iter(out_lines)
        self.assertTrue(all(any(line == o for o in it) for line in base_lines), "base content changed")
        root, idx = index(res.output)
        # every reference resolves to an element of the DEST type
        for r in root.iter():
            if isinstance(r.tag, str) and r.get("DEST"):
                target = idx.get(r.text.strip())
                self.assertIsNotNone(target, r.text)
                self.assertEqual(local(target), r.get("DEST"), r.text)
        # children are in schema order
        for el in root.iter():
            order = xmlorder.ORDER.get(local(el)) if isinstance(el.tag, str) else None
            if order:
                ranks = [order.index(local(c)) for c in el if isinstance(c.tag, str) and local(c) in order]
                self.assertEqual(ranks, sorted(ranks), f"order of {local(el)} children")
        # gateway mappings: CAN -> ETH and ETH -> CAN
        gw = idx["/Topology/Ecus/Gateway_GwEcu"]
        maps = [(m.findtext(q("SOURCE-I-PDU-REF")), m.findtext(".//" + q("TARGET-I-PDU-REF")))
                for m in gw.iter(q("I-PDU-MAPPING"))]
        self.assertEqual(len(maps), 5)
        self.assertIn(("/Topology/Clusters/Body_Cluster/Body/DoorStatus_PT",
                       "/Topology/Clusters/EthCluster/Eth_VLAN10/DoorStatus_oBody_Eth_PT"), maps)
        self.assertIn(("/Topology/Clusters/EthCluster/Eth_VLAN10/GwCommand_oBody_Eth_PT",
                       "/Topology/Clusters/Body_Cluster/Body/GwCommand_oBody_PT"), maps)
        # header ids and socket connections
        ids = {p.rsplit("/", 1)[-1]: int(e.findtext(q("HEADER-ID")))
               for p, e in idx.items() if local(e) == "SO-CON-I-PDU-IDENTIFIER"}
        self.assertEqual(ids["EngineData_oBody_Eth_ID"], 0x1000)
        conn = idx["/Topology/Clusters/EthCluster/Eth_VLAN10/SA_GwEcu_Tx/GwEcu_to_Tester"]
        refs = [x.text for x in conn.iter(q("SO-CON-I-PDU-IDENTIFIER-REF"))]
        self.assertEqual(len(refs), 5)       # existing LampCmd + 4 CAN -> ETH routes
        rx_sock = idx["/Topology/Clusters/EthCluster/Eth_VLAN10/SA_GwEcu_CanGw_Rx"]
        self.assertEqual(rx_sock.findtext(".//" + q("PORT-NUMBER")), "42001")
        self.assertEqual(rx_sock.findtext(q("CONNECTOR-REF")), "/Topology/Ecus/GwEcu/GwEcu_Eth_VLAN10")
        # port directions seen from the gateway ECU
        ports = {p.rsplit("/", 1)[-1]: e.findtext(q("COMMUNICATION-DIRECTION"))
                 for p, e in idx.items() if local(e) in ("I-PDU-PORT", "FRAME-PORT")}
        self.assertEqual(ports["EngineData_oBody_Eth_GwEcu_Eth_VLAN10"], "OUT")
        self.assertEqual(ports["GwCommand_oBody_Eth_GwEcu_Eth_VLAN10"], "IN")
        self.assertEqual(ports["GwCommand_oBody_CN_Body"], "OUT")
        self.assertEqual(ports["EngineData_oBody_CN_Body"], "IN")
        # CAN frame triggering of a new frame
        ft = idx["/Topology/Clusters/Body_Cluster/Body/BrakeStatus_oBody_FT"]
        self.assertEqual(ft.findtext(q("CAN-ADDRESSING-MODE")), "EXTENDED")
        self.assertEqual(ft.findtext(q("CAN-FRAME-RX-BEHAVIOR")), "CAN-FD")
        self.assertEqual(ft.findtext(q("IDENTIFIER")), str(0x300))
        # ETH PDU copies the signal layout and shares the system signals
        eth = idx["/Communication/PDUs/BrakeStatus_oBody_Eth"]
        self.assertEqual(eth.findtext(q("LENGTH")), "16")
        maps = {m.findtext(q("SHORT-NAME")): (m.findtext(q("START-POSITION")), m.findtext(q("PACKING-BYTE-ORDER")))
                for m in eth.iter(q("I-SIGNAL-TO-I-PDU-MAPPING"))}
        self.assertEqual(maps["BrakePressure"], ("7", "MOST-SIGNIFICANT-BYTE-FIRST"))
        s_can = idx["/Communication/Signals/BrakePressure_oBrakeStatus_oBody"]
        s_eth = idx["/Communication/Signals/BrakePressure_oBrakeStatus_oBody_Eth"]
        self.assertEqual(s_can.findtext(q("SYSTEM-SIGNAL-REF")), s_eth.findtext(q("SYSTEM-SIGNAL-REF")))
        # existing CAN PDU: ETH copy of its signals
        door = idx["/Communication/PDUs/DoorStatus_oBody_Eth"]
        self.assertEqual([m.findtext(q("SHORT-NAME")) for m in door.iter(q("I-SIGNAL-TO-I-PDU-MAPPING"))],
                         ["DoorOpen"])
        # new elements are listed in the SYSTEM
        fibex = {x.text for x in idx["/System/GwSystem"].iter(q("FIBEX-ELEMENT-REF"))}
        self.assertIn("/Topology/Ecus/Gateway_GwEcu", fibex)
        self.assertIn("/Communication/PDUs/GwCommand_oBody_Eth", fibex)
        self._xsd(res.output)

    def test_new_cluster_and_rerun(self):
        cfg = config(self.out)
        cfg.buses[0].new_channel = True
        cfg.buses[0].bus = "Chassis"
        res = generate(make_plan(cfg))
        root, idx = index(res.output)
        self.assertIn("/Topology/Clusters/Chassis_Cluster/Chassis", idx)
        self.assertIn("/Topology/Ecus/GwEcu/CN_Chassis", idx)
        self.assertIn("/Topology/Ecus/GwEcu/CT_Chassis", idx)
        cl = idx["/Topology/Clusters/Chassis_Cluster"]
        self.assertEqual(cl.findtext(".//" + q("CAN-FD-BAUDRATE")), "2000000")   # the DBC has an FD frame
        comm = [x.text for x in idx["/Topology/Clusters/Chassis_Cluster/Chassis"].iter(q("COMMUNICATION-CONNECTOR-REF"))]
        self.assertEqual(comm, ["/Topology/Ecus/GwEcu/CN_Chassis"])
        self._xsd(res.output)
        # running again on the output finds every route already in place
        cfg2 = config(os.path.join(self.tmp, "again.arxml"))
        cfg2.base = res.output
        cfg2.buses[0].channel = "Chassis"
        cfg2.ethernet.eth_to_can = SocketSide(local_socket="SA_GwEcu_CanGw_Rx", remote_socket="SA_Remote_CanGw_Tx")
        plan2 = make_plan(cfg2)
        self.assertEqual(plan2.errors, [])
        self.assertEqual(plan2.enabled_routes, [])
        self.assertTrue(all("already routed" in r.reason for r in plan2.routes if r.message.name != "NmGwEcu"))

    def test_config_roundtrip(self):
        cfg = config(self.out)
        cfg.buses[0].messages = {"DoorStatus": {"enabled": False}}
        path = os.path.join(self.tmp, "gw.json")
        cfg.save(path)
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertEqual(raw["ethernet"]["eth_to_can"]["local_port"], 42001)
        with open(path, "rb") as fh:                    # as saved by Notepad: UTF-8 with BOM
            data = fh.read()
        with open(path, "wb") as fh:
            fh.write(codecs.BOM_UTF8 + data)
        back = GatewayConfig.load(path)
        self.assertEqual(os.path.normcase(back.base), os.path.normcase(BASE))
        self.assertEqual(back.buses[0].messages, {"DoorStatus": {"enabled": False}})
        plan = make_plan(back)
        self.assertFalse({r.message.name: r for r in plan.routes}["DoorStatus"].enabled)

    def test_base_inventory(self):
        b = Base(BASE)
        self.assertEqual(b.ecus(), ["/Topology/Ecus/GwEcu"])
        ch = b.eth_channels()[0]
        self.assertEqual(ch.vlan, 10)
        self.assertEqual({e.ip for e in ch.endpoints}, {"10.0.10.1", "10.0.10.2"})
        local_sock = [s for s in ch.sockets if s.connector][0]
        self.assertEqual(local_sock.port, 42000)
        self.assertEqual(local_sock.connections[0].remotes, ["/Topology/Clusters/EthCluster/Eth_VLAN10/SA_Tester_Rx"])
        self.assertEqual(b.package_for("I-SIGNAL"), "/Communication/Signals")
        self.assertIsNotNone(b.frame_triggering("/Topology/Clusters/Body_Cluster/Body", 0x200, False))

    # ------------------------------------------------------------------ base file without Ethernet
    def _can_only(self, **eth):
        cfg = GatewayConfig(base=CAN_ONLY, output=self.out)
        cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", messages=ids(False)))
        cfg.ethernet.can_to_eth = SocketSide(local_port=42000, remote_ip="10.0.20.2", remote_port=42000)
        cfg.ethernet.eth_to_can = SocketSide(local_port=42001, remote_ip="10.0.20.2", remote_port=42001)
        for k, v in eth.items():
            setattr(cfg.ethernet, k, v)
        return cfg

    def test_base_without_ethernet_needs_ecu_ip(self):
        plan = make_plan(self._can_only())
        self.assertTrue(any("IP address of GwEcu" in e for e in plan.errors), plan.errors)

    def test_base_without_ethernet_creates_cluster(self):
        plan = make_plan(self._can_only(vlan_id=20, ecu_ip="10.0.20.1", mac="02:00:00:00:00:20"))
        self.assertEqual(plan.errors, [])
        self.assertTrue(plan.eth_cluster_new and plan.eth_channel_new and plan.eth_connector_new)
        self.assertTrue(plan.eth_controller_new and plan.local_endpoint_new)
        res = generate(plan)
        root, idx = index(res.output)
        ch = idx["/Topology/Clusters/EthernetCluster/Channel_VLAN20"]
        self.assertEqual(ch.findtext(".//" + q("VLAN-IDENTIFIER")), "20")
        self.assertEqual([x.text for x in ch.iter(q("COMMUNICATION-CONNECTOR-REF"))],
                         ["/Topology/Ecus/GwEcu/CN_GwEcu_VLAN20"])
        nep = idx["/Topology/Clusters/EthernetCluster/Channel_VLAN20/NEP_GwEcu_VLAN20"]
        self.assertEqual(nep.findtext(".//" + q("IPV-4-ADDRESS")), "10.0.20.1")
        conn = idx["/Topology/Ecus/GwEcu/CN_GwEcu_VLAN20"]
        self.assertEqual(conn.findtext(q("COMM-CONTROLLER-REF")), "/Topology/Ecus/GwEcu/CT_GwEcu_Eth")
        self.assertEqual(conn.findtext(".//" + q("NETWORK-ENDPOINT-REF")),
                         "/Topology/Clusters/EthernetCluster/Channel_VLAN20/NEP_GwEcu_VLAN20")
        ctrl = idx["/Topology/Ecus/GwEcu/CT_GwEcu_Eth"]
        self.assertEqual(ctrl.findtext(".//" + q("MAC-UNICAST-ADDRESS")), "02:00:00:00:00:20")
        self.assertEqual(ctrl.findtext(".//" + q("SEND-ACTIVITY")), "SENT-TAGGED")
        self.assertEqual(ctrl.findtext(".//" + q("VLAN-REF")), "/Topology/Clusters/EthernetCluster/Channel_VLAN20")
        self.assertIsNotNone(idx["/Topology/Clusters/EthernetCluster"].get("UUID"))   # base file uses UUIDs
        fibex = {x.text for x in root.iter(q("FIBEX-ELEMENT-REF"))}
        self.assertIn("/Topology/Clusters/EthernetCluster", fibex)
        sock = idx["/Topology/Clusters/EthernetCluster/Channel_VLAN20/SA_GwEcu_CanGw_Tx"]
        self.assertEqual(sock.findtext(q("CONNECTOR-REF")), "/Topology/Ecus/GwEcu/CN_GwEcu_VLAN20")
        self.assertEqual(len(list(idx["/Topology/Ecus/Gateway_GwEcu"].iter(q("I-PDU-MAPPING")))), 5)
        for r in root.iter():
            if isinstance(r.tag, str) and r.get("DEST"):
                self.assertIn(r.text.strip(), idx, r.text)
        self._xsd(res.output)

    def test_untagged_channel(self):
        plan = make_plan(self._can_only(ecu_ip="10.0.20.1"))
        self.assertEqual(plan.errors, [])
        res = generate(plan)
        root, idx = index(res.output)
        ch = idx["/Topology/Clusters/EthernetCluster/Channel_Untagged"]
        self.assertIsNone(ch.find(q("VLAN")))
        self.assertEqual(idx["/Topology/Ecus/GwEcu/CT_GwEcu_Eth"].findtext(".//" + q("SEND-ACTIVITY")),
                         "SENT-UNTAGGED")
        self._xsd(res.output)

    def test_remote_ip_must_differ_from_ecu_ip(self):
        cfg = self._can_only(vlan_id=20, ecu_ip="10.0.20.1")
        cfg.ethernet.eth_to_can.remote_ip = "10.0.20.1"
        plan = make_plan(cfg)
        self.assertTrue(any("remote IP 10.0.20.1" in e for e in plan.errors), plan.errors)

    def test_new_vlan_in_existing_cluster(self):
        cfg = config(self.out, new_channel=True, vlan_id=30, ecu_ip="10.0.30.1")
        cfg.ethernet.can_to_eth = SocketSide(local_port=43000, remote_ip="10.0.30.2", remote_port=43000)
        cfg.ethernet.eth_to_can = SocketSide(local_port=43001, remote_ip="10.0.30.2", remote_port=43001)
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self.assertFalse(plan.eth_cluster_new)
        self.assertFalse(plan.eth_controller_new)          # the ECU's controller is reused
        res = generate(plan)
        root, idx = index(res.output)
        self.assertIn("/Topology/Clusters/EthCluster/Channel_VLAN30", idx)
        port = idx["/Topology/Ecus/GwEcu/GwEcu_EthCtrl/GwEcu_EthPort"]
        self.assertEqual([x.text for x in port.iter(q("VLAN-REF"))],
                         ["/Topology/Clusters/EthCluster/Eth_VLAN10", "/Topology/Clusters/EthCluster/Channel_VLAN30"])
        self.assertEqual(idx["/Topology/Ecus/GwEcu/CN_GwEcu_VLAN30"].findtext(q("COMM-CONTROLLER-REF")),
                         "/Topology/Ecus/GwEcu/GwEcu_EthCtrl")
        self._xsd(res.output)

    # ------------------------------------------------------------------ only DBC files, no base file
    def _no_base(self, **cfg_fields):
        cfg = self._can_only(vlan_id=20, ecu_ip="10.0.20.1")
        cfg.base = ""
        for k, v in cfg_fields.items():
            setattr(cfg, k, v)
        return cfg

    def test_without_base_file(self):
        cfg = self._no_base(schema="AUTOSAR_00048")
        cfg.ethernet.ecu_ip = ""
        self.assertTrue(any("IP address of GwEcu" in e for e in make_plan(cfg).errors))
        cfg.ethernet.ecu_ip = "10.0.20.1"
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.ecu, "/Topology/HardwareComponents/GwEcu")       # ECU = DBC node
        res = generate(plan)
        with open(res.output, encoding="utf-8") as fh:
            self.assertIn("AUTOSAR_00048.xsd", fh.read(600))
        root, idx = index(res.output)
        system = idx["/System/System"]
        fibex = {x.text for x in system.iter(q("FIBEX-ELEMENT-REF"))}
        for path in ("/Topology/HardwareComponents/GwEcu", "/Topology/Clusters/Body_Cluster",
                     "/Topology/Clusters/EthernetCluster", "/Topology/HardwareComponents/Gateway_GwEcu"):
            self.assertIn(path, idx)
            self.assertIn(path, fibex)
        self.assertIn("/Topology/HardwareComponents/GwEcu/CN_Body", idx)
        self.assertIn("/DataTypes/BaseTypes/uint8", idx)
        self.assertEqual(len(list(idx["/Topology/HardwareComponents/Gateway_GwEcu"].iter(q("I-PDU-MAPPING")))), 5)
        for r in root.iter():
            if isinstance(r.tag, str) and r.get("DEST"):
                self.assertIn(r.text.strip(), idx, r.text)
                self.assertEqual(local(idx[r.text.strip()]), r.get("DEST"), r.text)
        self._xsd(res.output)

    def test_without_base_file_ecu_name_and_output(self):
        cfg = self._no_base(ecu="Zone Gateway")
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.ecu, "/Topology/HardwareComponents/Zone_Gateway")
        cfg.output = ""
        self.assertTrue(any("output file" in e for e in make_plan(cfg).errors))

    # ------------------------------------------------------------------ DaVinci project as the source
    def _project(self, extra_input: str = ""):
        """A DaVinci project folder whose merged communication description is the synthetic base file."""
        proj = os.path.join(self.tmp, "Proj")
        os.makedirs(os.path.join(proj, "Config", "System"))
        shutil.copy(BASE, os.path.join(proj, "Config", "System", "Communication.arxml"))
        dpa = os.path.join(proj, "Proj.dpa")
        with open(dpa, "w", encoding="utf-8") as fh:
            fh.write('''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<ProjectAssistant Version="5.24.40 SP3">
    <General><Name>Proj</Name></General>
    <References><OEMCommunicationExtract>Config/System/Communication.arxml</OEMCommunicationExtract></References>
    <Display>
        <FileSet Id="">
            <File Order="0" EcuInstance="GwEcu" Hash="0" FileCategory="legacy_communication_data">$(DpaProjectFolder)/Body.dbc</File>
            EXTRA
        </FileSet>
        <Merge>
            <Path Id="ECU-INSTANCE" ARPath="/Topology/Ecus/GwEcu"/>
            <Path Id="SYSTEM" ARPath="/System/GwSystem"/>
        </Merge>
    </Display>
</ProjectAssistant>
'''.replace("EXTRA", f'<File Order="1" EcuInstance="GwEcu" Hash="0" FileCategory="communication_system_extract">'
                      f'{extra_input}</File>' if extra_input else ""))
        return dpa

    def test_project_reader(self):
        from ecucstudio.gateway import dvproject
        p = dvproject.read(self._project())
        self.assertEqual(p.ecu_path, "/Topology/Ecus/GwEcu")
        self.assertEqual(p.system_path, "/System/GwSystem")
        self.assertTrue(p.communication.endswith(os.path.join("Config", "System", "Communication.arxml")))
        self.assertEqual(p.inputs[0].category, "legacy_communication_data")
        base = dvproject.load_communication(p)
        self.assertEqual(dvproject.ecu_can_channels(base, p.ecu_path), [("/Topology/Clusters/Body_Cluster/Body", 1, 0)])
        db = dvproject.channel_database(base, "/Topology/Clusters/Body_Cluster/Body", p.ecu_path)
        m = db.messages[0]
        self.assertEqual((db.name, m.name, m.can_id, m.length, m.cycle_ms, m.receivers), ("Body_Cluster", "DoorStatus",
                                                                                        0x200, 2, 100, ["GwEcu"]))

    def test_project_as_source_writes_an_additional_input_file(self):
        cfg = GatewayConfig(base=self._project(), output=self.out)
        cfg.buses.append(BusInput(channel="Body"))
        cfg.ethernet.can_to_eth = SocketSide(local_socket="SA_GwEcu_Tx", remote_socket="SA_Tester_Rx")
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self.assertTrue(plan.delta)
        self.assertEqual([r.message.name for r in plan.enabled_routes], ["DoorStatus"])
        r = plan.enabled_routes[0]
        self.assertEqual(r.can_pt, "/Topology/Clusters/Body_Cluster/Body/DoorStatus_PT")   # existing CAN element
        res = generate(plan)
        root, idx = index(res.output)
        base_root, base_idx = index(BASE)
        # only Ethernet / gateway content: no CAN cluster, frame or CAN PDU is defined again
        self.assertNotIn("CAN-FRAME", {local(e) for e in idx.values()})
        self.assertNotIn("/Topology/Clusters/Body_Cluster", idx)
        self.assertIn("/Communication/PDUs/DoorStatus_oBody_Cluster_Eth", idx)
        # existing parents are skeletons: SHORT-NAME only, no UUID (DaVinci rejects a UUID used in two files)
        conn = idx["/Topology/Clusters/EthCluster/Eth_VLAN10/SA_GwEcu_Tx/GwEcu_to_Tester"]
        self.assertEqual([x.text for x in conn.iter(q("SO-CON-I-PDU-IDENTIFIER-REF"))],
                         ["/Topology/Clusters/VLAN10_Ids/DoorStatus_oBody_Cluster_Eth_ID"])
        for p in ("/Topology/Clusters/EthCluster", "/Topology/Ecus/GwEcu"):
            self.assertIsNone(idx[p].get("UUID"), p)
        # the project's SYSTEM as a skeleton (no UUID) listing only what this file defines: DaVinci merges it into the
        # project system (DaVinci Developer's data mapping lists only the signals of the system's FIBEX-ELEMENTS)
        self.assertEqual([p for p, e in idx.items() if local(e) == "SYSTEM"], ["/System/GwSystem"])
        system = idx["/System/GwSystem"]
        self.assertIsNone(system.get("UUID"))
        self.assertEqual([local(c) for c in system if isinstance(c.tag, str)], ["SHORT-NAME", "FIBEX-ELEMENTS"])
        fibex = {x.text for x in system.iter(q("FIBEX-ELEMENT-REF"))}
        self.assertIn("/Communication/PDUs/DoorStatus_oBody_Cluster_Eth", fibex)
        self.assertTrue(all(p in idx and idx[p].get("UUID") for p in fibex), fibex)     # defined here
        base_uuids = {e.get("UUID") for e in base_root.iter() if isinstance(e.tag, str) and e.get("UUID")}
        self.assertFalse(base_uuids & {e.get("UUID") for e in root.iter() if isinstance(e.tag, str) and e.get("UUID")})
        # every reference resolves in project + new file
        union = dict(base_idx)
        union.update(idx)
        for ref in root.iter():
            if isinstance(ref.tag, str) and ref.get("DEST"):
                self.assertIn(ref.text.strip(), union, ref.text)
                self.assertEqual(local(union[ref.text.strip()]), ref.get("DEST"), ref.text)
        gw = [m for m in root.iter(q("I-PDU-MAPPING"))]
        self.assertEqual([m.findtext(q("SOURCE-I-PDU-REF")) for m in gw], [r.can_pt])
        self._xsd(res.output)

    # ------------------------------------------------------------------ suggested Ethernet settings
    def test_suggest_with_existing_ethernet(self):
        from ecucstudio.gateway.suggest import apply, suggest
        cfg = GatewayConfig(base=BASE, output=self.out)
        cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", messages=ids()))
        sugg = {x.field: x.value for x in suggest(cfg)}
        self.assertEqual(sugg["ethernet.channel"], "/Topology/Clusters/EthCluster/Eth_VLAN10")
        self.assertNotIn("ethernet.ecu_ip", sugg)                      # the ECU already has an address
        self.assertEqual(sugg["ethernet.can_to_eth.remote_ip"], "10.0.10.2")      # partner of the ECU
        self.assertEqual((sugg["ethernet.can_to_eth.local_port"], sugg["ethernet.eth_to_can.local_port"]),
                         (42001, 42002))                               # next free pair after 42000
        apply(cfg, suggest(cfg))
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self._xsd(generate(plan).output)

    def test_suggest_without_ethernet(self):
        from ecucstudio.gateway.suggest import apply, suggest
        cfg = GatewayConfig(base=CAN_ONLY, output=self.out)
        cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", messages=ids(False)))
        cfg.ethernet.vlan_id = 30
        sugg = {x.field: x.value for x in suggest(cfg)}
        self.assertEqual(sugg["ethernet.ecu_ip"], "192.168.30.1")
        self.assertEqual(sugg["ethernet.eth_to_can.remote_ip"], "192.168.30.2")
        self.assertEqual(sugg["ethernet.mac"], "02:00:C0:A8:1E:01")     # new controller
        self.assertEqual(sugg["ethernet.can_to_eth.local_port"], 50000)
        apply(cfg, suggest(cfg))
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self._xsd(generate(plan).output)

    def test_suggest_keeps_user_values_and_new_vlan(self):
        from ecucstudio.gateway.suggest import apply, suggest
        cfg = GatewayConfig(base=BASE, output=self.out, buses=[BusInput(dbc=DBC, node="GwEcu", messages=ids())])
        cfg.ethernet.new_channel = True
        cfg.ethernet.can_to_eth.local_port = 4000
        sugg = suggest(cfg)
        fields = {x.field: x.value for x in sugg}
        self.assertEqual(fields["ethernet.vlan_id"], 20)                # next free VLAN after 10
        self.assertEqual(fields["ethernet.ecu_ip"], "192.168.20.1")
        applied = apply(cfg, sugg)
        self.assertEqual(cfg.ethernet.can_to_eth.local_port, 4000)      # user value kept
        self.assertNotIn("ethernet.can_to_eth.local_port", {x.field for x in applied})
        self.assertEqual(make_plan(cfg).errors, [])

    # ------------------------------------------------------------------ editing an existing gateway
    def _generated(self):
        cfg = config(self.out)
        generate(make_plan(cfg))
        return self.out

    def test_existing_routes(self):
        from ecucstudio.gateway.existing import GatewayModel
        m = GatewayModel(self._generated())
        self.assertEqual(collections.Counter(r.direction for r in m.routes), {"CAN->ETH": 4, "ETH->CAN": 1})
        r = m.find_routes("BrakeStatus_oBody_Eth")[0]
        self.assertEqual((r.can.can_id, r.can.extended, r.can.fd, r.can.channel_name), (0x300, True, True, "Body"))
        self.assertEqual([h.header_id for h in r.eth.ids], [0x300])
        self.assertEqual([h.connections for h in r.eth.ids],
                         [["/Topology/Clusters/EthCluster/Eth_VLAN10/SA_GwEcu_Tx/GwEcu_to_Tester"]])
        self.assertEqual(m.find_routes("DoorStatus")[0].can.frame, "DoorStatus")      # frame from the base file
        self.assertEqual(m.check(), [])
        self.assertEqual(len(m.sockets()), 4)
        self.assertEqual({e.owner for e in m.endpoints()}, {"GwEcu", ""})

    def test_existing_header_id(self):
        from ecucstudio.gateway.existing import EditError, GatewayModel
        m = GatewayModel(self._generated())
        engine = m.find_routes("EngineData_oBody_Eth")[0].eth.ids[0].path
        with self.assertRaises(EditError):                 # used by LampCmd on the same socket
            m.set_header_id(engine, "0x100")
        with self.assertRaises(EditError):
            m.set_header_id(engine, "0x1FFFFFFFF")
        self.assertFalse(m.dirty)
        m.set_header_id(engine, "00004660")                # leading zeros: decimal
        m.set_header_id(engine, "0x1100")
        self.assertTrue(m.dirty)
        m.save()
        m2 = GatewayModel(self.out)
        self.assertEqual(m2.find_routes("EngineData_oBody_Eth")[0].eth.ids[0].header_id, 0x1100)
        self.assertTrue(os.path.exists(self.out + ".bak"))

    def test_existing_move_connection(self):
        from ecucstudio.gateway.existing import GatewayModel
        m = GatewayModel(self._generated())
        h = m.find_routes("DoorStatus_oBody_Eth")[0].eth.ids[0]
        rx_conn = "/Topology/Clusters/EthCluster/Eth_VLAN10/SA_GwEcu_CanGw_Rx/SA_GwEcu_CanGw_Rx_to_SA_Remote_CanGw_Tx"
        self.assertIn(rx_conn, m.connection_choices(h.path))
        m.move_header_id(h.path, h.connections[0], rx_conn)
        self.assertEqual(m.find_routes("DoorStatus_oBody_Eth")[0].eth.ids[0].connections, [rx_conn])
        m.save()
        root, idx = index(self.out)
        tx = idx["/Topology/Clusters/EthCluster/Eth_VLAN10/SA_GwEcu_Tx/GwEcu_to_Tester"]
        self.assertNotIn(h.path, [x.text for x in tx.iter(q("SO-CON-I-PDU-IDENTIFIER-REF"))])
        self._xsd(self.out)

    def test_existing_delete_route(self):
        from ecucstudio.gateway.existing import GatewayModel
        m = GatewayModel(self._generated())
        removed = m.delete_routes(m.find_routes("GwCommand_oBody_Eth"))
        self.assertEqual(removed["I-PDU-MAPPING"], 1)
        self.assertEqual(len(m.routes), 4)
        m.save()
        root, idx = index(self.out)
        for gone in ("/Communication/PDUs/GwCommand_oBody_Eth",
                     "/Topology/Clusters/EthCluster/Eth_VLAN10/GwCommand_oBody_Eth_PT",
                     "/Topology/Ecus/GwEcu/GwEcu_Eth_VLAN10/GwCommand_oBody_Eth_GwEcu_Eth_VLAN10",
                     "/Topology/Clusters/VLAN10_Ids/GwCommand_oBody_Eth_ID",
                     "/Communication/Signals/Cmd_oGwCommand_oBody_Eth"):
            self.assertNotIn(gone, idx)
        for kept in ("/Communication/PDUs/GwCommand_oBody", "/Communication/Frames/GwCommand_oBody",
                     "/Topology/Clusters/Body_Cluster/Body/GwCommand_oBody_PT",
                     "/Communication/SystemSignals/Cmd_oGwCommand_oBody"):
            self.assertIn(kept, idx)
        fibex = {x.text for x in root.iter(q("FIBEX-ELEMENT-REF"))}
        self.assertNotIn("/Communication/PDUs/GwCommand_oBody_Eth", fibex)
        for r in root.iter():
            if isinstance(r.tag, str) and r.get("DEST"):
                self.assertIn(r.text.strip(), idx, r.text)
        self._xsd(self.out)
        # mapping only: the Ethernet PDU stays
        m = GatewayModel(self.out)
        m.delete_routes(m.find_routes("DoorStatus_oBody_Eth"), cleanup=False)
        self.assertIn("/Communication/PDUs/DoorStatus_oBody_Eth", m.base.by_path)

    def test_existing_sockets_and_endpoints(self):
        from ecucstudio.gateway.existing import EditError, GatewayModel
        m = GatewayModel(self._generated())
        rx = next(s for s in m.sockets() if s.name == "SA_GwEcu_CanGw_Rx")
        with self.assertRaises(EditError):                 # same address and protocol as SA_GwEcu_Tx
            m.set_port(rx.path, 42000)
        m.set_port(rx.path, 42100)
        tester = next(e for e in m.endpoints() if e.name == "NEP_Tester")
        with self.assertRaises(EditError):
            m.set_endpoint(tester.path, ip="10.0.10.1")    # the ECU's address
        with self.assertRaises(EditError):
            m.set_endpoint(tester.path, ip="10.0.10.300")
        m.set_endpoint(tester.path, ip="10.0.10.20", mask="255.255.0.0")
        m.save()
        m2 = GatewayModel(self.out)
        self.assertEqual(next(s for s in m2.sockets() if s.name == "SA_GwEcu_CanGw_Rx").port, 42100)
        self.assertEqual({(e.ip, e.mask) for e in m2.endpoints() if e.name == "NEP_Tester"},
                         {("10.0.10.20", "255.255.0.0")})

    def test_existing_cli(self):
        import contextlib
        import io
        from ecucstudio.gateway import cli
        path = self._generated()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["routes", path]), 0)
            self.assertEqual(cli.main(["edit", path, "--header", "DoorStatus_oBody_Eth=0x2200",
                                       "--delete", "GwCommand_oBody_Eth"]), 0)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["edit", path, "--header", "EngineData_oBody_Eth=0x2200"]), 1)
        self.assertIn("5 route(s)", buf.getvalue())
        from ecucstudio.gateway.existing import GatewayModel
        m = GatewayModel(path)
        self.assertEqual(len(m.routes), 4)
        self.assertEqual(m.find_routes("DoorStatus_oBody_Eth")[0].eth.ids[0].header_id, 0x2200)

    def test_existing_project_file(self):
        """The additional input file of a DaVinci project: the CAN side is outside the file."""
        from ecucstudio.gateway.existing import GatewayModel
        cfg = GatewayConfig(base=self._project(), output=self.out)
        cfg.buses.append(BusInput(channel="Body"))
        cfg.ethernet.can_to_eth = SocketSide(local_socket="SA_GwEcu_Tx", remote_socket="SA_Tester_Rx")
        generate(make_plan(cfg))
        m = GatewayModel(self.out)
        self.assertEqual([r.direction for r in m.routes], ["?->ETH"])
        self.assertIn("not in this file", m.routes[0].notes[0])
        m.set_header_id(m.routes[0].eth.ids[0].path, "0x7777")
        m.delete_routes(m.routes)
        self.assertEqual(m.routes, [])
        m.save()

    # ------------------------------------------------------------------ regenerating an imported gateway file
    def _dbc_only(self, out):
        cfg = GatewayConfig(base="", output=out)
        cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", messages=ids(False)))
        e = cfg.ethernet
        e.vlan_id, e.ecu_ip = 20, "10.0.20.1"
        e.can_to_eth = SocketSide(local_port=42000, remote_ip="10.0.20.2", remote_port=42000)
        e.eth_to_can = SocketSide(local_port=42001, remote_ip="10.0.20.2", remote_port=42001)
        return cfg

    def test_regen_unchanged_is_identical(self):
        from ecucstudio.gateway.regen import config_from_file, read_meta
        generate(make_plan(self._dbc_only(self.out)))
        with open(self.out, "rb") as fh:
            v1 = fh.read()
        meta = read_meta(Base(self.out).root)
        self.assertTrue(meta["owned"]["elements"])
        cfg, notes = config_from_file(self.out)
        self.assertEqual(os.path.normcase(cfg.previous), os.path.normcase(self.out))
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self.assertEqual({r.change for r in plan.enabled_routes}, {"kept"})
        self.assertEqual(plan.removed, [])
        generate(plan)
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), v1)
        self._xsd(self.out)

    def test_regen_changes_keep_header_ids(self):
        from ecucstudio.gateway.existing import GatewayModel
        from ecucstudio.gateway.regen import config_from_file
        generate(make_plan(self._dbc_only(self.out)))
        before = {r.eth.name: r.eth.ids[0].header_id for r in GatewayModel(self.out).routes}
        self.assertEqual(before["ExtSameId_oBody_Eth"], 0x1001)          # entered: EngineData has 0x100
        cfg, _ = config_from_file(self.out)
        cfg.buses[0].messages["EngineData"] = {"enabled": False}       # remove a message
        # add a bus (the same DBC: its CAN ids are on the same link again, so header ids are entered for them)
        cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", new_channel=True, bus="Chassis", messages={
            "DoorStatus": {"header_id": "0x1200"}, "BrakeStatus": {"header_id": "0x1300"},
            "ExtSameId": {"header_id": "0x1101"}}))
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        r = {(x.bus.name, x.message.name): x for x in plan.routes}
        # the same CAN id from the same Ethernet node on both buses is one message: one Ethernet PDU (1:N)
        self.assertIs(r[("Chassis", "GwCommand")].fanout_of, r[("Body", "GwCommand")])
        self.assertEqual([p.eth_pdu for p in plan.removed], ["EngineData_oBody_Eth"])
        changes = collections.Counter(r.change for r in plan.enabled_routes)
        self.assertEqual(changes, {"kept": 4, "new": 5})
        generate(plan)
        after = {r.eth.name: r.eth.ids[0].header_id for r in GatewayModel(self.out).routes}
        self.assertNotIn("EngineData_oBody_Eth", after)
        for name in ("DoorStatus_oBody_Eth", "ExtSameId_oBody_Eth", "BrakeStatus_oBody_Eth", "GwCommand_oBody_Eth"):
            self.assertEqual(after[name], before[name], name)              # kept
        self.assertNotIn(after["EngineData_oChassis_Eth"], {after["DoorStatus_oBody_Eth"], after["ExtSameId_oBody_Eth"]})
        root, idx = index(self.out)
        self.assertNotIn("/Communication/PDUs/EngineData_oBody_Eth", idx)
        self.assertIn("/Topology/Clusters/Chassis_Cluster/Chassis", idx)
        for r in root.iter():
            if isinstance(r.tag, str) and r.get("DEST"):
                self.assertIn(r.text.strip(), idx, r.text)
        self._xsd(self.out)
        # removing the bus again removes its routes
        cfg, _ = config_from_file(self.out)
        cfg.buses = cfg.buses[:1]
        plan = make_plan(cfg)
        self.assertEqual(len(plan.removed), 5)
        generate(plan)
        self.assertNotIn("/Topology/Clusters/Chassis_Cluster", index(self.out)[1])

    def test_regen_drops_old_collision_flags(self):
        """A header id with a collision flag of an older version (bits 29..31) becomes the CAN id again."""
        from ecucstudio.gateway.existing import GatewayModel
        from ecucstudio.gateway.regen import config_from_file
        generate(make_plan(self._dbc_only(self.out)))
        m = GatewayModel(self.out)
        m.set_header_id(m.find_routes("DoorStatus_oBody_Eth")[0].eth.ids[0].path, "0x20000200")
        m.save()
        cfg, _ = config_from_file(self.out)
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual((r["DoorStatus"].header_id, r["DoorStatus"].header_note), (0x200, ""))
        self.assertEqual((r["ExtSameId"].header_id, r["ExtSameId"].header_note), (0x1001, "set by user"))
        self.assertTrue(any("collision flag" in w and "Body/DoorStatus 0x20000200 -> 0x00000200" in w
                            for w in plan.warnings), plan.warnings)
        # with the collision flag option the flagged header id of the previous file is kept
        cfg, _ = config_from_file(self.out)
        cfg.header.collision_flag = True
        plan = make_plan(cfg)
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual((r["DoorStatus"].header_id, r["DoorStatus"].header_note),
                         (0x20000200, "kept from the previous file"))
        self.assertFalse(any("collision flag" in w for w in plan.warnings), plan.warnings)

    def test_regen_kept_channel_id_follows_the_rule(self):
        """A header id <channel id><CAN id> kept from the previous file becomes the CAN id again when the CAN id is
        no longer twice on the link (the channel id rule wins over the previous file; ids set by the user stay)."""
        from ecucstudio.gateway.existing import GatewayModel
        from ecucstudio.gateway.regen import config_from_file
        generate(make_plan(self._dbc_only(self.out)))
        m = GatewayModel(self.out)
        m.set_header_id(m.find_routes("DoorStatus_oBody_Eth")[0].eth.ids[0].path, "0x00030200")
        m.save()
        cfg, _ = config_from_file(self.out)
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual((r["DoorStatus"].header_id, r["DoorStatus"].header_note), (0x200, ""))
        self.assertEqual((r["ExtSameId"].header_id, r["ExtSameId"].header_note), (0x1001, "set by user"))
        self.assertTrue(any("CAN channel id rule" in w and "Body/DoorStatus 0x00030200 -> 0x00000200" in w
                            for w in plan.warnings), plan.warnings)

    def _imported(self, gen_cfg: GatewayConfig, dpa: str):
        """Simulate the DaVinci import of the gateway file generated with *gen_cfg*: the project's communication
        description becomes base + gateway (same elements at the same paths)."""
        cfg = GatewayConfig(base=BASE, output=os.path.join(os.path.dirname(dpa), "Config", "System",
                                                             "Communication.arxml"), ethernet=gen_cfg.ethernet)
        off = {"enabled": False}
        cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", channel="Body", bus="Body_Cluster", tx=False,
                                  messages={"EngineData": off, "BrakeStatus": off, "ExtSameId": off}))
        plan = make_plan(cfg)
        self.assertEqual([r.message.name for r in plan.enabled_routes], ["DoorStatus"])
        generate(plan)

    def test_regen_project_file(self):
        from ecucstudio.gateway.regen import config_from_file
        delta = os.path.join(self.tmp, "GwEcu_CanEthGateway.arxml")
        dpa = self._project(extra_input=delta)
        cfg = GatewayConfig(base=dpa, output=delta)
        cfg.buses.append(BusInput(channel="Body"))
        cfg.ethernet.can_to_eth = SocketSide(local_socket="SA_GwEcu_Tx", remote_socket="SA_Tester_Rx")
        generate(make_plan(cfg))
        with open(delta, "rb") as fh:
            v1 = fh.read()
        self._imported(cfg, dpa)
        # without "previous" the imported routes look already routed: nothing would be written again
        plain = make_plan(GatewayConfig(base=dpa, output=delta, buses=[BusInput(channel="Body")],
                                        ethernet=cfg.ethernet))
        self.assertEqual(plain.enabled_routes, [])
        # with the previous file the imported elements are taken out and everything is regenerated
        cfg2, _ = config_from_file(delta)
        plan = make_plan(cfg2)
        self.assertEqual(plan.errors, [])
        self.assertEqual([r.change for r in plan.enabled_routes], ["kept"])
        generate(plan)
        with open(delta, "rb") as fh:
            self.assertEqual(fh.read(), v1)

    def test_regen_old_file_without_metadata(self):
        """Files of older versions carry no configuration: it is reconstructed from the content."""
        from ecucstudio.gateway.regen import config_from_file
        delta = os.path.join(self.tmp, "GwEcu_CanEthGateway.arxml")
        dpa = self._project(extra_input=delta)
        cfg = GatewayConfig(base=dpa, output=delta)
        cfg.buses.append(BusInput(channel="Body"))
        cfg.ethernet.can_to_eth = SocketSide(local_port=43000, remote_ip="10.0.10.7", remote_port=43000)
        cfg.ethernet.eth_to_can = SocketSide(local_port=43001, remote_ip="10.0.10.7", remote_port=43001)
        generate(make_plan(cfg))
        xf = Base(delta).xf                                  # strip the metadata = file of an older version
        admin = xf.root.find(q("ADMIN-DATA"))
        xf.root.remove(admin)
        xf.save(backup=False)
        before_root, before = index(delta)
        self._imported(cfg, dpa)
        cfg2, notes = config_from_file(delta)
        self.assertTrue(any("older version" in n for n in notes))
        self.assertEqual(os.path.normcase(cfg2.base), os.path.normcase(dpa))      # project found
        self.assertTrue(cfg2.options.only_previous)
        self.assertEqual(cfg2.ethernet.can_to_eth.local_port, 43000)
        self.assertEqual(cfg2.ethernet.can_to_eth.remote_ip, "10.0.10.7")
        plan = make_plan(cfg2)
        self.assertEqual(plan.errors, [])
        generate(plan)
        after_root, after = index(delta)
        self.assertEqual(set(before), set(after))
        self.assertEqual({p: e.get("UUID") for p, e in before.items()}, {p: e.get("UUID") for p, e in after.items()})

    def test_regen_cli(self):
        import contextlib
        import io
        from ecucstudio.gateway import cli
        generate(make_plan(self._dbc_only(self.out)))
        conf = os.path.join(self.tmp, "gw.json")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["reopen", self.out, "-o", conf]), 0)
            self.assertEqual(cli.main(["plan", self.out]), 0)
            self.assertEqual(cli.main(["generate", self.out]), 0)
        self.assertIn("5 route(s) kept, 0 new, 0 removed", buf.getvalue())
        with open(conf, encoding="utf-8") as fh:
            self.assertTrue(json.load(fh)["previous"])

    # ------------------------------------------------------------------ CAN -> CAN
    def _two_buses(self, out, base=BASE, eth=True):
        cfg = config(out) if eth else GatewayConfig(base=base, output=out)
        cfg.base = base
        if not eth:
            cfg.buses.append(BusInput(dbc=DBC, node="GwEcu"))
            cfg.options.eth_routes = False
        # Chassis/GwCommand (0x300) goes to the same node as Body/BrakeStatus (extended 0x300): a header id is entered
        cfg.buses.append(BusInput(dbc=CHASSIS, node="GwEcu", messages={"GwCommand": {"header_id": "0x1300"}}))
        return cfg

    def _can_maps(self, path):
        """(source PT, target PT) of the I-PDU-MAPPINGs between two CAN PDU triggerings."""
        _, idx = index(path)
        out = set()
        for m in (e for e in idx.values() if local(e) == "GATEWAY"):
            for x in m.iter(q("I-PDU-MAPPING")):
                s, t = x.findtext(q("SOURCE-I-PDU-REF")), x.findtext(".//" + q("TARGET-I-PDU-REF"))
                if "Eth" not in s and "Eth" not in t:
                    out.add((s.rsplit("/", 1)[-1], t.rsplit("/", 1)[-1]))
        return out

    def _refs_resolve(self, path):
        root, idx = index(path)
        for r in root.iter():
            if isinstance(r.tag, str) and r.get("DEST"):
                target = idx.get(r.text.strip())
                self.assertIsNotNone(target, r.text)
                self.assertEqual(local(target), r.get("DEST"), r.text)
        return root, idx

    def test_can2can_pairing(self):
        plan = make_plan(self._two_buses(self.out))
        self.assertEqual(plan.errors, [])
        can = {c.key: c for c in plan.can_routes}
        self.assertEqual(set(can), {"Body/EngineData->Chassis/EngineData", "Body/ExtSameId->Chassis/ExtSameId",
                                    "Body/DoorStatus->Chassis/DoorStatus", "Chassis/GwCommand->Body/GwCommand",
                                    "Body/BrakeStatus->Chassis/GW_BrakeStatus"})
        self.assertTrue(can["Body/EngineData->Chassis/EngineData"].enabled)
        self.assertTrue(can["Chassis/GwCommand->Body/GwCommand"].enabled)
        brake = can["Body/BrakeStatus->Chassis/GW_BrakeStatus"]
        self.assertTrue(brake.enabled)
        self.assertEqual(brake.match, "same name without gateway prefix")
        self.assertTrue(any("1 of the 2 signals" in n for n in brake.notes), brake.notes)
        self.assertIn("length differs", can["Body/ExtSameId->Chassis/ExtSameId"].reason)
        self.assertIn("signal layout differs", can["Body/DoorStatus->Chassis/DoorStatus"].reason)
        # a message fed from the other CAN bus is not also fed from Ethernet; the source still goes to Ethernet
        r = {(x.bus.name, x.message.name, x.direction): x for x in plan.routes}
        for key in (("Chassis", "EngineData", ETH_TO_CAN), ("Chassis", "GW_BrakeStatus", ETH_TO_CAN),
                    ("Body", "GwCommand", ETH_TO_CAN)):
            self.assertFalse(r[key].enabled, key)
            self.assertIn("CAN->CAN", r[key].reason)
        self.assertTrue(r[("Chassis", "DoorStatus", ETH_TO_CAN)].enabled)      # its CAN route is off
        self.assertTrue(r[("Body", "EngineData", CAN_TO_ETH)].enabled)
        # deselecting a CAN route gives the message back to Ethernet
        cfg = self._two_buses(self.out)
        cfg.can_gateway["Body/EngineData->Chassis/EngineData"] = {"enabled": False}
        plan = make_plan(cfg)
        r = {(x.bus.name, x.message.name, x.direction): x for x in plan.routes}
        self.assertTrue(r[("Chassis", "EngineData", ETH_TO_CAN)].enabled)
        self.assertEqual(len(plan.enabled_can_routes), 2)
        # CAN -> CAN off
        cfg = self._two_buses(self.out)
        cfg.options.can_routes = False
        self.assertEqual(make_plan(cfg).can_routes, [])

    def test_can2can_generate(self):
        res = generate(make_plan(self._two_buses(self.out)))
        self.assertEqual(len(res.can_routes), 3)
        self._refs_resolve(res.output)
        self.assertEqual(self._can_maps(res.output), {
            ("EngineData_oBody_PT", "EngineData_oChassis_PT"),
            ("BrakeStatus_oBody_PT", "GW_BrakeStatus_oChassis_PT"),
            ("GwCommand_oChassis_PT", "GwCommand_oBody_PT")})
        _, idx = index(res.output)
        ports = {p.rsplit("/", 1)[-1]: e.findtext(q("COMMUNICATION-DIRECTION"))
                 for p, e in idx.items() if local(e) == "I-PDU-PORT"}
        self.assertEqual(ports["EngineData_oChassis_CN_Chassis"], "OUT")
        self.assertEqual(ports["GwCommand_oChassis_CN_Chassis"], "IN")
        self.assertEqual(ports["GwCommand_oBody_CN_Body"], "OUT")
        # the CAN side of a message that also goes to Ethernet exists once (1:N)
        pts = [p for p in idx if p.endswith("/EngineData_oBody_PT")]
        self.assertEqual(len(pts), 1)
        self._xsd(res.output)

    def test_can_only_mode(self):
        """Only CAN -> CAN: no Ethernet settings are needed and no Ethernet element is written."""
        for base in (CAN_ONLY, ""):
            out = os.path.join(self.tmp, f"can_only_{bool(base)}.arxml")
            plan = make_plan(self._two_buses(out, base=base, eth=False))
            self.assertEqual(plan.errors, [])
            self.assertEqual(plan.enabled_routes, [])
            self.assertEqual(len(plan.enabled_can_routes), 3)
            res = generate(plan)
            self.assertFalse([k for k in res.created if k.startswith(("ETHERNET", "SOCKET", "SO-CON", "NETWORK"))],
                             res.created)
            self.assertEqual(res.created["I-PDU-MAPPING"], 3)
            self._refs_resolve(out)
            self.assertEqual(len(self._can_maps(out)), 3)
            self._xsd(out)

    def test_can2can_match_by_id_and_links(self):
        renamed = os.path.join(self.tmp, "chassis_renamed.dbc")
        with open(CHASSIS, encoding="utf-8") as fh:
            text = fh.read().replace("BO_ 256 EngineData:", "BO_ 256 EngData_Fwd:")
        with open(renamed, "w", encoding="utf-8") as fh:
            fh.write(text)
        cfg = self._two_buses(self.out)
        cfg.buses[1].dbc = renamed
        can = {c.key: c for c in make_plan(cfg).can_routes}
        c = can["Body/EngineData->Chassis/EngData_Fwd"]
        self.assertTrue(c.enabled)
        self.assertEqual(c.match, "renamed: same CAN id and length")
        cfg.options.can_match_id = False
        self.assertNotIn("Body/EngineData->Chassis/EngData_Fwd", {c.key for c in make_plan(cfg).can_routes})
        # received on two buses: N:1 is not routed until a link chooses the source (CAN -> CAN only: Body2 has the
        # CAN ids of Body, they cannot go to the same Ethernet node again)
        cfg = self._two_buses(self.out, eth=False)
        cfg.buses.append(BusInput(dbc=DBC, node="GwEcu", new_channel=True, bus="Body2"))
        can = {c.key: c for c in make_plan(cfg).can_routes}
        c = next(c for c in can.values() if c.dst.message.name == "EngineData" and c.dst.bus.name == "Chassis")
        self.assertFalse(c.enabled)
        self.assertIn("received on 2 buses", c.reason)
        cfg.can_links.append({"src_bus": "Body2", "src_msg": "EngineData", "dst_bus": "Chassis",
                              "dst_msg": "EngineData"})
        plan = make_plan(cfg)
        can = {c.key: c for c in plan.can_routes}
        c = can["Body2/EngineData->Chassis/EngineData"]
        self.assertTrue(c.enabled)
        self.assertEqual(c.match, "link")
        res = generate(plan)
        self.assertIn(("EngineData_oBody2_PT", "EngineData_oChassis_PT"), self._can_maps(res.output))
        # a link to a message the node does not send there is reported
        cfg.can_links.append({"src_bus": "Body", "src_msg": "EngineData", "dst_bus": "Chassis", "dst_msg": "Nope"})
        self.assertTrue(any("CAN link" in w for w in make_plan(cfg).warnings))
        # links survive the JSON configuration
        conf = os.path.join(self.tmp, "gw.json")
        cfg.can_gateway["x"] = {"enabled": False}
        cfg.save(conf)
        back = GatewayConfig.load(conf)
        self.assertEqual(back.can_links, cfg.can_links)
        self.assertEqual(back.can_gateway, cfg.can_gateway)

    def test_can2can_regeneration(self):
        from ecucstudio.gateway.regen import config_from_file
        generate(make_plan(self._two_buses(self.out, base="", eth=False)))
        with open(self.out, "rb") as fh:
            v1 = fh.read()
        cfg, _ = config_from_file(self.out)
        self.assertFalse(cfg.options.eth_routes)
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        self.assertEqual([c.change for c in plan.enabled_can_routes], ["kept"] * 3)
        generate(plan)
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), v1)
        # deselect one CAN route: it is reported as removed and its mapping is gone
        cfg, _ = config_from_file(self.out)
        cfg.can_gateway["Chassis/GwCommand->Body/GwCommand"] = {"enabled": False}
        plan = make_plan(cfg)
        self.assertEqual([(p.direction, p.dst_pt.rsplit("/", 1)[-1]) for p in plan.removed],
                         [("CAN->CAN", "GwCommand_oBody_PT")])
        generate(plan)
        self.assertEqual(self._can_maps(self.out), {("EngineData_oBody_PT", "EngineData_oChassis_PT"),
                                                    ("BrakeStatus_oBody_PT", "GW_BrakeStatus_oChassis_PT")})
        self._refs_resolve(self.out)
        self._xsd(self.out)

    # ------------------------------------------------------------------ Ethernet peers
    def _peers(self, out, **messages):
        cfg = self._dbc_only(out)
        cfg.ethernet.default_peer = "Central"
        cfg.ethernet.peers.append(EthPeer("ZoneB", SocketSide(remote_ip="10.0.20.3", remote_port=42000),
                                          SocketSide(remote_ip="10.0.20.3", remote_port=42001)))
        cfg.buses[0].messages = messages or {"EngineData": {"eth_peers": ["Central", "ZoneB"]},
                                             "DoorStatus": {"eth_peers": ["ZoneB"]},
                                             "ExtSameId": {"eth_peers": ["ZoneB"], "header_id": "0x1001"},
                                             "GwCommand": {"eth_peer": "ZoneB"}}
        return cfg

    def test_eth_peers(self):
        plan = make_plan(self._peers(self.out))
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual(r["EngineData"].peers, ["Central", "ZoneB"])
        self.assertEqual(r["BrakeStatus"].peers, ["Central"])           # default peer
        self.assertEqual(r["GwCommand"].peers, ["ZoneB"])
        self.assertEqual(set(plan.sides), {(CAN_TO_ETH, "Central"), (CAN_TO_ETH, "ZoneB"), (ETH_TO_CAN, "ZoneB")})
        # one sending port for every peer: the local socket is shared
        self.assertEqual(plan.sides[(CAN_TO_ETH, "Central")].local, plan.sides[(CAN_TO_ETH, "ZoneB")].local)
        # ExtSameId (0x100) goes to ZoneB like EngineData (0x100): a header id is entered for it
        self.assertEqual(r["ExtSameId"].header_id, 0x1001)
        res = generate(plan)
        root, idx = self._refs_resolve(res.output)
        ch = "/Topology/Clusters/EthernetCluster/Channel_VLAN20"
        self.assertEqual(idx[f"{ch}/SA_ZoneB_CanGw_Rx"].findtext(".//" + q("PORT-NUMBER")), "42000")
        self.assertEqual(idx[f"{ch}/NEP_ZoneB"].findtext(".//" + q("IPV-4-ADDRESS")), "10.0.20.3")

        def ids(conn):
            return {x.text.rsplit("/", 1)[-1] for x in idx[conn].iter(q("SO-CON-I-PDU-IDENTIFIER-REF"))}
        tx = f"{ch}/SA_GwEcu_CanGw_Tx"
        self.assertEqual(ids(f"{tx}/SA_GwEcu_CanGw_Tx_to_SA_Remote_CanGw_Rx"),
                         {"EngineData_oBody_Eth_ID", "BrakeStatus_oBody_Eth_ID"})
        self.assertEqual(ids(f"{tx}/SA_GwEcu_CanGw_Tx_to_SA_ZoneB_CanGw_Rx"),
                         {"EngineData_oBody_Eth_ID", "DoorStatus_oBody_Eth_ID", "ExtSameId_oBody_Eth_ID"})
        self.assertEqual(ids(f"{ch}/SA_GwEcu_CanGw_Rx/SA_GwEcu_CanGw_Rx_to_SA_ZoneB_CanGw_Tx"),
                         {"GwCommand_oBody_Eth_ID"})
        # one identifier (one header id) per PDU, also for two destinations
        self.assertEqual(len([p for p, e in idx.items() if local(e) == "SO-CON-I-PDU-IDENTIFIER"]), 5)
        self._xsd(res.output)
        # the table shows the peers
        from ecucstudio.gateway import report
        rows = {row[4]: row for row in report.route_rows(plan)}
        self.assertEqual(rows["EngineData"][report.COLUMNS.index("Peer")], "Central, ZoneB")

    def test_eth_peers_errors_and_roundtrip(self):
        plan = make_plan(self._peers(self.out, DoorStatus={"eth_peers": ["Nobody"]}))
        self.assertTrue(any("'Nobody' is not defined" in e for e in plan.errors), plan.errors)
        cfg = self._peers(self.out)
        cfg.ethernet.peers.append(EthPeer("ZoneB"))
        self.assertTrue(any("used twice" in e for e in make_plan(cfg).errors))
        cfg = self._peers(self.out)
        conf = os.path.join(self.tmp, "gw.json")
        cfg.save(conf)
        back = GatewayConfig.load(conf)
        self.assertEqual(back.ethernet.peers, cfg.ethernet.peers)
        self.assertEqual(back.ethernet.default_peer, "Central")
        # regeneration of a file with peers is unchanged
        from ecucstudio.gateway.regen import config_from_file
        generate(make_plan(cfg))
        with open(self.out, "rb") as fh:
            v1 = fh.read()
        cfg2, _ = config_from_file(self.out)
        self.assertEqual([p.name for p in cfg2.ethernet.peers], ["ZoneB"])
        plan = make_plan(cfg2)
        self.assertEqual({r.change for r in plan.enabled_routes}, {"kept"})
        generate(plan)
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), v1)

    # ------------------------------------------------------------------ bus of another ECU (zone) over Ethernet
    def test_bus_of_another_ecu(self):
        cabin = os.path.join(self.tmp, "Cabin.dbc")
        with open(cabin, "w", encoding="utf-8") as fh:
            fh.write('VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ZoneB Seat\n\n'
                     'BO_ 256 EngineData: 8 ZoneB\n SG_ EngineSpeed : 0|16@1+ (0.25,0) [0|16383.75] "rpm" Seat\n'
                     ' SG_ EngineTemp : 16|8@1- (1,-40) [-40|87] "degC" Seat\n\n'
                     'BO_ 768 GwCommand: 4 Seat\n SG_ Cmd : 0|8@1+ (1,0) [0|255] "" ZoneB\n'
                     ' SG_ Counter : 8|4@1+ (1,0) [0|15] "" ZoneB\n\n'
                     'BO_ 512 DoorStatus: 4 ZoneB\n SG_ DoorOpen : 0|1@1+ (1,0) [0|1] "" Seat\n\n'
                     'BA_DEF_ "DBName" STRING ;\nBA_DEF_DEF_ "DBName" "";\nBA_ "DBName" "Cabin";\n')
        cfg = config(self.out)
        cfg.ethernet.default_peer = "Central"
        cfg.buses.append(BusInput(dbc=cabin, node="ZoneB", remote_ecu="ZoneB"))
        plan = make_plan(cfg)
        self.assertTrue(any(e.startswith("ZoneB: enter its IP address") for e in plan.errors), plan.errors)
        cfg.ethernet.peers.append(EthPeer("ZoneB", SocketSide(remote_ip="10.0.10.3", remote_port=50001),
                                          SocketSide(remote_ip="10.0.10.3", remote_port=50000)))
        plan = make_plan(cfg)
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertEqual(r["EngineData"].peers, ["Central", "ZoneB"])      # everything received goes to Central too
        self.assertEqual(r["GwCommand"].peers, ["ZoneB"])              # ZoneB receives it on its bus
        self.assertEqual(r["DoorStatus"].peers, ["Central"])               # length differs: not to ZoneB
        self.assertTrue(any("not routed to ZoneB" in w for w in plan.warnings))
        self.assertTrue(any("forwarded to Central and to another zone ECU: Body/EngineData (ZoneB)" in w
                            for w in plan.warnings), plan.warnings)
        self.assertEqual(plan.can_routes, [])                          # never CAN -> CAN with another ECU's bus
        self.assertEqual([bp.name for bp in plan.buses], ["Body"])     # its bus is not generated
        res = generate(plan)
        root, idx = index(res.output)
        self.assertFalse([p for p in idx if "Cabin" in p])
        self.assertIn("/Topology/Clusters/EthCluster/Eth_VLAN10/SA_ZoneB_CanGw_Rx", idx)

    def test_bus_of_another_ecu_in_regeneration(self):
        """Updating a gateway file with only its messages: the messages another ECU needs / feeds are switched on."""
        from ecucstudio.gateway.regen import config_from_file
        cabin = os.path.join(self.tmp, "Cabin.dbc")
        with open(cabin, "w", encoding="utf-8") as fh:
            fh.write('VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ZoneB Seat\n\n'
                     'BO_ 256 EngineData: 8 ZoneB\n SG_ EngineSpeed : 0|16@1+ (0.25,0) [0|16383.75] "rpm" Seat\n'
                     ' SG_ EngineTemp : 16|8@1- (1,-40) [-40|87] "degC" Seat\n\n'
                     'BO_ 768 GwCommand: 4 Seat\n SG_ Cmd : 0|8@1+ (1,0) [0|255] "" ZoneB\n'
                     ' SG_ Counter : 8|4@1+ (1,0) [0|15] "" ZoneB\n\n'
                     'BA_DEF_ "DBName" STRING ;\nBA_DEF_DEF_ "DBName" "";\nBA_ "DBName" "Cabin";\n')
        cfg = config(self.out)
        cfg.buses[0].messages = dict(ids(), EngineData={"enabled": False}, GwCommand={"enabled": False})
        generate(make_plan(cfg))                                        # the file made before, without both
        cfg2, _ = config_from_file(self.out)
        cfg2.options.only_previous = True                              # keep only the messages of the file ...
        cfg2.buses[0].messages = {"EngineData": ids()["EngineData"]}
        plan = make_plan(cfg2)
        r = {x.message.name: x for x in plan.routes}
        self.assertFalse(r["EngineData"].enabled)
        self.assertEqual(r["EngineData"].reason, "not in the previous gateway file")
        cfg2.buses.append(BusInput(dbc=cabin, node="ZoneB", remote_ecu="ZoneB"))    # ... then add ZoneB's bus
        cfg2.ethernet.peers.append(EthPeer("ZoneB", SocketSide(remote_ip="10.0.10.3", remote_port=50001),
                                           SocketSide(remote_ip="10.0.10.3", remote_port=50000)))
        plan = make_plan(cfg2)
        self.assertEqual(plan.errors, [])
        r = {x.message.name: x for x in plan.routes}
        self.assertTrue(r["EngineData"].enabled)
        self.assertEqual(r["EngineData"].change, "new")
        self.assertEqual(r["EngineData"].peers[1:], ["ZoneB"])
        self.assertTrue(r["GwCommand"].enabled)
        self.assertEqual(r["GwCommand"].peers, ["ZoneB"])
        self.assertTrue(any("GwEcu -> ZoneB (CAN -> ETH): 1 message(s): Body/EngineData" in i and
                            "ZoneB -> GwEcu (ETH -> CAN): 1 message(s): Body/GwCommand" in i for i in plan.infos),
                        plan.infos)
        self.assertTrue(r["DoorStatus"].change == "kept")

    def test_new_vlan_that_already_exists(self):
        plan = make_plan(config(self.out, new_channel=True, vlan_id=10, ecu_ip="10.0.10.5"))
        self.assertTrue(any("already has VLAN 10" in e for e in plan.errors), plan.errors)

    def _xsd(self, path):
        xsd = os.environ.get("ECUCSTUDIO_TEST_XSD")
        if not xsd:
            return
        schema = etree.XMLSchema(etree.parse(xsd))
        ok = schema.validate(etree.parse(path))
        self.assertTrue(ok, "\n".join(str(e) for e in list(schema.error_log)[:10]))


if __name__ == "__main__":
    unittest.main()
