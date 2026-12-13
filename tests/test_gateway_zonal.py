"""Zonal network: ECU -> ECU routes from the routing table (topology/planner.py, TopologyPlanner._pair_table)."""
import csv
import os
import shutil
import tempfile
import unittest

from ecucstudio.gateway.config import BusInput, GatewayConfig
from ecucstudio.gateway.planner import CLASH_HELP
from ecucstudio.gateway.topology import TopologyConfig, generate_topology, make_topology_plan
from ecucstudio.gateway.topology.config import EcuNode, PeerNode

try:
    import cantools  # noqa: F401
    HAVE_CANTOOLS = True
except ImportError:
    HAVE_CANTOOLS = False

HEADER = ["", "Signal name", "Src Message/PDU name", "Src Protocol (CAN/Ethernet/LIN)",
          "Receive CAN Container PduID(Hex)/ ETH Pdu ID (Hex)", "Routing Type (Signal = 1, Message = 0)",
          "HW-Accelerator (LLCE/PFE) (Yes = 1, No = 0)", "BusA", "BusB", "BusC", "Lin1",
          "Dest Signal name", "Dest Message/PDU name", "Dest Protocol (CAN/Ethernet/LIN)",
          "Transmit CAN Container PduID(Hex)/ ETH Pdu ID (Hex)"]
ROWS = [  # index, signal, message, protocol, id, type, hw, BusA, BusB, BusC, Lin1, dst signal, dst message ...
    ["0", "", "EngineData", "CAN_FD", "0x100", "0", "1", "S", "D", "", "", "", "EngineData", "CAN_FD", "0x100"],
    ["1", "", "Wheel", "CAN_FD", "0x101", "0", "1", "S", "", "D", "", "", "Wheel", "CAN_FD", "0x101"],
    ["2", "EngSpeed", "EngineData", "CAN_FD", "0x100", "1", "0", "S", "", "D", "", "Speed", "BodyInfo", "CAN_FD",
     "0x300"],
    ["3", "", "Door", "CAN_FD", "0x200", "0", "0", "", "", "S", "", "", "Door", "CAN_FD", "0x200"],
    ["4", "", "Door", "CAN_FD", "0x200", "0", "0", "D", "", "S", "", "", "Door", "CAN_FD", "0x200"],
    ["5", "LinSig", "LinMsg", "LIN", "0x10", "1", "0", "", "", "D", "S", "Spare", "BodyInfo", "CAN_FD", "0x300"],
]


def _dbc(folder, name, nodes, msgs):
    text = 'VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ' + " ".join(nodes) + "\n\n"
    for mid, mname, length, sender, sigs in msgs:
        text += f"BO_ {mid} {mname}: {length} {sender}\n"
        for sname, start, slen, rcv in sigs:
            text += f' SG_ {sname} : {start}|{slen}@1+ (1,0) [0|0] "" {rcv}\n'
        text += "\n"
    text += f'BA_DEF_ "DBName" STRING ;\nBA_DEF_DEF_ "DBName" "";\nBA_ "DBName" "{name}";\n'
    path = os.path.join(folder, name + ".dbc")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def _sigs(rcv, *names):
    return [(n, 8 * i, 8, rcv) for i, n in enumerate(names)]


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class ZonalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = t = tempfile.mkdtemp()
        a = _dbc(t, "BusA", ["ZoneA", "Engine"], [
            (256, "EngineData", 8, "Engine", _sigs("ZoneA", "EngSpeed", "EngTemp")),
            (257, "Wheel", 8, "Engine", _sigs("ZoneA", "WheelSpeed")),
            (258, "Extra", 8, "Engine", _sigs("ZoneA", "ExtraSig")),
            (512, "Door", 8, "ZoneA", _sigs("Engine", "DoorState"))])
        b = _dbc(t, "BusB", ["ZoneA", "Dash"], [(256, "EngineData", 8, "ZoneA", _sigs("Dash", "EngSpeed", "EngTemp"))])
        c = _dbc(t, "BusC", ["ZoneB", "Body"], [
            (257, "Wheel", 8, "ZoneB", _sigs("Body", "WheelSpeed")),
            (258, "Extra", 8, "ZoneB", _sigs("Body", "ExtraSig")),
            (768, "BodyInfo", 8, "ZoneB", _sigs("Body", "Speed", "Spare")),
            (512, "Door", 8, "Body", _sigs("ZoneB", "DoorState"))])
        table = os.path.join(t, "routing.csv")
        with open(table, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(HEADER)
            w.writerows(ROWS)
        self.cfg = cfg = TopologyConfig(name="net", one_socket=True, routing_table=table, table_hw=True,
                                        default_peer="Central")
        cfg.cross.also_to_default_peer = True
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        for name, ip, port, dbcs in (("ZoneA", "10.0.9.2", 41200, (a, b)), ("ZoneB", "10.0.9.3", 41300, (c,))):
            g = GatewayConfig(output=os.path.join(t, f"{name}_Gateway.arxml"), ecu=name,
                              buses=[BusInput(dbc=p, node=name) for p in dbcs])
            g.options.dbc_imported = True
            cfg.ecus.append(EcuNode(name=name, ip=ip, tx_port=port, gateway=g))
        cfg.save(os.path.join(t, "network.json"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def routes(self, tplan, ecu):
        return {(r.key, r.direction): r for r in tplan.plans[ecu].routes}

    def test_routes_between_ecus_come_from_the_table(self):
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        # only the table pairs ECUs: Extra has the same name on both ECUs but is not in the table
        self.assertEqual([(c.key, c.enabled) for c in tplan.cross],
                         [("ZoneA/BusA/Wheel -> ZoneB/BusC/Wheel", True), ("ZoneB/BusC/Door -> ZoneA/BusA/Door", True)])
        a, b = self.routes(tplan, "ZoneA"), self.routes(tplan, "ZoneB")
        # CAN -> ETH: always to the central node, and to the ECU the table names
        self.assertEqual(a["BusA/Wheel", "CAN->ETH"].peers, ["ZoneB", "Central"])
        self.assertEqual(a["BusA/Extra", "CAN->ETH"].peers, ["Central"])
        self.assertEqual(a["BusA/EngineData", "CAN->ETH"].peers, ["ZoneB", "Central"])   # signal row: message only
        # ETH -> CAN: from the ECU the table names, else from the central node
        self.assertEqual(b["BusC/Wheel", "ETH->CAN"].peers, ["ZoneA"])
        self.assertEqual(b["BusC/Wheel", "ETH->CAN"].header_id, a["BusA/Wheel", "CAN->ETH"].header_id)
        self.assertEqual(b["BusC/Extra", "ETH->CAN"].peers, ["Central"])
        self.assertEqual(a["BusA/Door", "ETH->CAN"].peers, ["ZoneB"])
        # inside ZoneA: CAN -> CAN (HW row routed, table_hw)
        self.assertEqual([cr.key for cr in tplan.plans["ZoneA"].enabled_can_routes],
                         ["BusA/EngineData->BusB/EngineData"])
        # the rows between ECUs are known in both ECUs' table status
        st = {e: {s.row.index: s for s in p.table_rows} for e, p in tplan.plans.items()}
        self.assertEqual((st["ZoneA"]["1"].status, st["ZoneB"]["1"].status), ("routed", "routed"))
        self.assertEqual((st["ZoneA"]["2"].status, st["ZoneB"]["2"].status), ("not supported", "not supported"))
        self.assertIn("ZoneA sends EngineData to ZoneB", st["ZoneB"]["2"].detail)
        self.assertEqual(st["ZoneB"]["3"].status, "problem")            # no destination network on an ECU: D empty
        self.assertEqual(st["ZoneB"]["5"].status, "LIN")
        self.assertTrue(any("signal gateway there" in w for w in tplan.warnings), tplan.warnings)
        # HW rows left to the accelerator: no ECU -> ECU route
        self.cfg.table_hw = False
        tplan = make_topology_plan(self.cfg)
        self.assertEqual([c.key for c in tplan.cross], ["ZoneB/BusC/Door -> ZoneA/BusA/Door"])
        st = {s.row.index: s for s in tplan.plans["ZoneB"].table_rows}
        self.assertEqual(st["1"].status, "HW accelerator")

    def test_zone_to_zone_check(self):
        """Zone -> zone check (TopologyPlanner._auto_pair, _verify_zones)."""
        from unittest import mock
        from ecucstudio.gateway.topology.planner import TopologyPlanner
        zone_a, zone_b = self.cfg.ecus
        zone_a.gateway.buses[0].messages = {"Extra": {"eth_peers": ["ZoneB", "Central"]}}
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        a, b = self.routes(tplan, "ZoneA"), self.routes(tplan, "ZoneB")
        # ZoneA sends Extra to ZoneB (network file), no table row: ZoneB takes that PDU, not the default peer's
        s, r = a["BusA/Extra", "CAN->ETH"], b["BusC/Extra", "ETH->CAN"]
        self.assertEqual((r.peers, r.eth_pdu, r.header_id), (["ZoneA"], s.eth_pdu, s.header_id))
        self.assertTrue(any("ZoneB/BusC/Extra takes the PDU ZoneA sends it" in w for w in tplan.warnings),
                        tplan.warnings)
        self.assertTrue(any("header ids match" in i for i in tplan.infos), tplan.infos)
        real = TopologyPlanner._assign_headers

        def route(second, ecu, key, direction):
            return next(x for x in second[ecu].plan.routes if (x.key, x.direction) == (key, direction))

        def odd(planner, second):           # a receiver with another header id than its sender (a bug elsewhere)
            real(planner, second)
            route(second, "ZoneB", "BusC/Wheel", "ETH->CAN").header_id = 0x7FF
        with mock.patch.object(TopologyPlanner, "_assign_headers", odd):
            tplan = make_topology_plan(self.cfg)
        self.assertEqual(self.routes(tplan, "ZoneB")["BusC/Wheel", "ETH->CAN"].header_id, 0x101)   # the sender's
        self.assertTrue(any("ZoneB/BusC/Wheel 0x000007FF -> 0x00000101" in w for w in tplan.warnings),
                        tplan.warnings)
        # two PDUs with one header id in one direction: ZoneA's Com sends another message with Wheel's CAN id
        zone_a.com = [{"message": "Other", "direction": "TX", "bus": "Old", "can_id": "0x101", "length": 4,
                       "peers": ["ZoneB"]}]
        zone_b.com = [{"message": "Other", "direction": "RX", "bus": "Old", "can_id": "0x101", "length": 4,
                       "peers": ["ZoneA"]}]
        tplan = make_topology_plan(self.cfg)
        self.assertTrue(any("used by two PDUs in one direction" in e and "ZoneA/BusA/Wheel" in e and
                            "ZoneA Com Other" in e for e in tplan.errors), tplan.errors)
        # a PDU ZoneB takes from ZoneA that ZoneA does not send
        zone_a.com = []
        zone_b.com = [{"message": "Ghost", "direction": "RX", "bus": "Old", "can_id": "0x7F0", "length": 8,
                       "peers": ["ZoneA"]}]
        tplan = make_topology_plan(self.cfg)
        self.assertTrue(any("does not send: ZoneB Com Ghost 0x000007F0 from ZoneA" in w for w in tplan.warnings),
                        tplan.warnings)

    def test_table_route_keeps_the_ethernet_nodes_of_the_message(self):
        """A routing table row pairs the ECUs: the Ethernet nodes the network file names for the message (zonal
        migration: a node merged into another zonal ECU receives it) stay among the peers."""
        self.cfg.peers.append(PeerNode(name="Other", ip="10.0.9.4", tx_port=41400))
        self.cfg.ecus[0].gateway.buses[0].messages = {"Wheel": {"eth_peers": ["Other", "Central"]}}
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        self.assertEqual(self.routes(tplan, "ZoneA")["BusA/Wheel", "CAN->ETH"].peers, ["ZoneB", "Other", "Central"])

    def test_generate_target_and_report(self):
        from ecucstudio.gateway import paths
        for e in self.cfg.ecus:
            e.generate = e.name == "ZoneB"
        tplan = make_topology_plan(self.cfg)
        res = dict(generate_topology(tplan))
        self.assertEqual(list(res), ["ZoneB"])
        self.assertTrue(os.path.isfile(res["ZoneB"].output))
        with open(res["ZoneB"].output, "rb") as fh:
            v1 = fh.read()
        self.assertNotIn(b"ADMIN-DATA", v1)           # the network file has the configuration, not the gateway file
        # generating again (the file is the previous one): the same file
        tplan = make_topology_plan(self.cfg)
        generate_topology(tplan)
        with open(res["ZoneB"].output, "rb") as fh:
            self.assertEqual(fh.read(), v1)
        rep = paths.report_of_topology(tplan)
        rows = {(r[0], r[5]): r for r in rep.table}
        self.assertEqual(rows["row 3 #1", "ZoneA"][6], "routed")
        self.assertEqual(rows["row 3 #1", "ZoneB"][6], "routed")
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "network_message_paths.html")))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "network.lock.json")))

    def test_two_com_tx_with_one_can_id_from_two_old_buses(self):
        """Header id rule v3: ZoneB's merged software sends two messages with one CAN id to ZoneA, its own message
        (sent on old bus channel 1) and one the old gateway built from its signals (sent on old bus channel 4): two
        header ids, each receiver takes the PDU of its message. With one channel for both (the old bus of the sending
        node for both): one header id twice on the link, an error."""
        self.cfg.ecus[0].gateway.buses[0].channel_id = 1
        self.cfg.ecus[0].gateway.buses[1].channel_id = 2
        self.cfg.ecus[1].gateway.buses[0].channel_id = 3
        tx = lambda m, ch, n: {"message": m, "direction": "TX", "bus": "OldX", "can_id": "0x340", "length": n,
                               "channel": ch, "peers": ["ZoneA"]}
        rx = lambda m, ch, n: {"message": m, "direction": "RX", "bus": "OldX", "can_id": "0x340", "length": n,
                               "channel": ch, "peers": ["ZoneB"]}
        self.cfg.ecus[1].com = [tx("LampSts", 1, 16), tx("LampAux", 4, 8)]
        self.cfg.ecus[0].com = [rx("LampAux", 4, 8), rx("LampSts", 1, 16)]
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        self.assertEqual(tplan.com_ids[("ZoneB", "ZoneA", "LampSts")][0], 0x00010340)
        self.assertEqual(tplan.com_ids[("ZoneB", "ZoneA", "LampAux")][0], 0x00040340)
        self.assertFalse(any("could take several PDUs" in w for w in tplan.warnings), tplan.warnings)
        self.cfg.ecus[1].com[1]["channel"] = 1
        tplan = make_topology_plan(self.cfg)
        self.assertTrue(any("0x00010340" in e and "two PDUs" in e for e in tplan.errors), tplan.errors)

    def test_same_can_id_on_one_link_gets_the_channel_id(self):
        """The user's rule: every CAN PDU on Ethernet whose CAN bus has a channel id gets header id <channel id (1 byte)>
        <CAN id (2 bytes)>, also a CAN id that is once in the network and a message row of the routing table (ECU ->
        ECU, Door and Wheel here); the channel of the bus the frame comes from; both ends of a link the same value; the
        Com PDUs on Ethernet of the network file too. A bus without channel id keeps the CAN id (a warning), twice on
        one link: an error as before."""
        from ecucstudio.gateway import planner
        self.assertEqual(planner.channel_header_id(5, 0x49A), 0x0005049A)
        self.assertIsNone(planner.channel_header_id(None, 0x49A))
        self.assertIsNone(planner.channel_header_id(3, 0x18FF0001))        # CAN id longer than 2 bytes
        self.assertEqual(planner.channel_header_id(0x0C, 0x80000123), 0x000C0123)   # reserved byte 0 (no bit 31)
        self.assertEqual(planner.bus_channel("0x07"), 7)
        self.assertIsNone(planner.bus_channel(0))
        # BusB gets another message with the CAN id of BusA/Extra (0x102); ZoneA sends both to Central
        _dbc(self.tmp, "BusB", ["ZoneA", "Dash"], [
            (256, "EngineData", 8, "ZoneA", _sigs("Dash", "EngSpeed", "EngTemp")),
            (258, "DashState", 4, "Dash", _sigs("ZoneA", "DashMode"))])
        tplan = make_topology_plan(self.cfg)
        self.assertTrue(any("header id 0x00000102" in e for e in tplan.errors), tplan.errors)
        self.assertTrue(any("without CAN channel id" in w and "DashState" in w for w in tplan.warnings),
                        tplan.warnings)
        self.assertFalse(any("keep the CAN id as header id" in w for w in tplan.warnings))   # nobody has channel ids
        bus_a, bus_b = self.cfg.ecus[0].gateway.buses
        bus_a.channel_id, bus_b.channel_id = 1, 2
        zone_b = self.cfg.ecus[1]
        zone_b.gateway.buses[0].channel_id = 3
        # ZoneB's merged software sends Door2 to ZoneA with the CAN id of Door (0x200), which its gateway routes
        # to ZoneA too (routing table rows 3 / 4)
        zone_b.com = [{"message": "Door2", "direction": "TX", "bus": "OldBody", "can_id": "0x200", "length": 4,
                       "channel": 9, "peers": ["ZoneA"]}]
        # ZoneA's merged software receives Door of the sender's CAN bus (BusC, channel 3) on the PDU that ZoneB sends
        # its gateway (BusC -> BusA): one PDU, not the channel of the receiving bus (BusA, channel 1)
        zone_a = self.cfg.ecus[0]
        zone_a.com = [{"message": "Door", "direction": "RX", "bus": "OldDoor", "can_id": "0x200", "length": 8,
                       "channel": 3, "peers": ["ZoneB"]}]
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        a, b = self.routes(tplan, "ZoneA"), self.routes(tplan, "ZoneB")
        self.assertEqual(a["BusA/Extra", "CAN->ETH"].header_id, 0x00010102)
        self.assertEqual(a["BusB/DashState", "CAN->ETH"].header_id, 0x00020102)
        self.assertEqual(a["BusB/DashState", "CAN->ETH"].header_note, "channel 2 + CAN id")
        self.assertEqual(b["BusC/Door", "CAN->ETH"].header_id, 0x00030200)            # message row: also
        self.assertEqual(a["BusA/Door", "ETH->CAN"].header_id, 0x00030200)            # the other end, the same
        self.assertEqual(tplan.com_ids[("ZoneB", "ZoneA", "Door2")][0], 0x00090200)   # the Com PDU
        self.assertIs(tplan.com_shared[("ZoneA", "Door")], a["BusA/Door", "ETH->CAN"])
        self.assertEqual(tplan.com_ids[("ZoneB", "ZoneA", "Door")][0], 0x00030200)    # on that PDU: its id
        # rule v3: the receiver takes the PDU of its message (Door), whatever the channel of its copy: not the other
        # PDU ZoneB sends with 0x200 and the channel 9 of the copy (its Com Door2, another message)
        zone_a.com[0]["channel"] = 9
        tp1 = make_topology_plan(self.cfg)
        self.assertIs(tp1.com_shared[("ZoneA", "Door")], self.routes(tp1, "ZoneA")["BusA/Door", "ETH->CAN"])
        self.assertEqual(tp1.com_ids[("ZoneB", "ZoneA", "Door")][0], 0x00030200)
        self.assertFalse(any("could take several PDUs" in w for w in tp1.warnings), tp1.warnings)
        zone_a.com[0]["channel"] = 1        # ZoneB sends no copy of channel 1: the PDU of Door (BusC/Door)
        self.assertEqual(make_topology_plan(self.cfg).com_shared[("ZoneA", "Door")].key, "BusA/Door")
        zone_a.com[0]["channel"] = 3
        self.assertEqual(a["BusA/Wheel", "CAN->ETH"].header_id, 0x00010101)           # message row: the source bus
        self.assertEqual(b["BusC/Wheel", "ETH->CAN"].header_id, 0x00010101)           # the other end, the same
        self.assertEqual(a["BusA/EngineData", "CAN->ETH"].header_id, 0x00010100)      # once in the network: also
        self.assertFalse(any("keep the CAN id as header id" in w for w in tplan.warnings), tplan.warnings)
        # page 4 filter "same id": the rows of a CAN id used twice on one link, not both ends of one PDU
        from ecucstudio.gateway import report
        items = [(e, r, row) for e in ("ZoneA", "ZoneB") for r, row in report.route_items(tplan.plans[e])]
        same = {(items[i][0], items[i][2][3], items[i][2][4], items[i][2][2]) for i in report.same_id_items(items)}
        self.assertIn(("ZoneA", "BusA", "Extra", "CAN->ETH"), same)
        self.assertIn(("ZoneA", "BusB", "DashState", "CAN->ETH"), same)
        self.assertNotIn(("ZoneA", "BusA", "Wheel", "CAN->ETH"), same)                # one PDU, two ends
        self.assertNotIn(("ZoneB", "BusC", "Wheel", "ETH->CAN"), same)
        # the same message (same layout) from two buses to one node (a backup bus): two PDUs, the receiver tells
        # them apart by the channel id
        _dbc(self.tmp, "BusB", ["ZoneA", "Dash"], [
            (256, "EngineData", 8, "ZoneA", _sigs("Dash", "EngSpeed", "EngTemp")),
            (258, "Extra", 8, "Engine", _sigs("ZoneA", "ExtraSig"))])
        zone_b.com = zone_a.com = []
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        a, b = self.routes(tplan, "ZoneA"), self.routes(tplan, "ZoneB")
        self.assertEqual(a["BusA/Extra", "CAN->ETH"].header_id, 0x00010102)
        self.assertEqual(a["BusB/Extra", "CAN->ETH"].header_id, 0x00020102)
        self.assertEqual(a["BusB/Extra", "CAN->ETH"].header_note, "channel 2 + CAN id")
        self.assertEqual(b["BusC/Extra", "ETH->CAN"].header_id, 0x00030102)           # Central -> BusC: its bus
        items = [(e, r, row) for e in ("ZoneA", "ZoneB") for r, row in report.route_items(tplan.plans[e])]
        same = {(items[i][0], items[i][2][3], items[i][2][4], items[i][2][2]) for i in report.same_id_items(items)}
        self.assertIn(("ZoneA", "BusA", "Extra", "CAN->ETH"), same)
        self.assertIn(("ZoneA", "BusB", "Extra", "CAN->ETH"), same)
        self.assertNotIn(("ZoneA", "BusA", "Wheel", "CAN->ETH"), same)
        # the ids of the last generation (lock file) follow the rule: a kept CAN id gets the channel id
        self.cfg.save_lock({"ZoneA/BusA/Extra": 0x102, "ZoneA/BusA/Wheel": 0x00010101,
                            "ZoneA/BusA/EngineData": 0x100})
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        a, b = self.routes(tplan, "ZoneA"), self.routes(tplan, "ZoneB")
        self.assertEqual(a["BusA/Extra", "CAN->ETH"].header_id, 0x00010102)
        self.assertEqual(a["BusA/Wheel", "CAN->ETH"].header_id, 0x00010101)
        self.assertEqual(a["BusA/Wheel", "CAN->ETH"].header_note, "kept (lock file)")
        self.assertEqual(b["BusC/Wheel", "ETH->CAN"].header_id, 0x00010101)            # the other end follows
        self.assertEqual(a["BusA/EngineData", "CAN->ETH"].header_id, 0x00010100)
        self.assertTrue(any("CAN channel id rule" in w and "ZoneA/BusA/Extra 0x00000102 -> 0x00010102" in w
                            and "ZoneA/BusA/EngineData 0x00000100 -> 0x00010100" in w for w in tplan.warnings),
                        tplan.warnings)
        os.remove(self.cfg.lock_path)
        # one bus without channel id: it keeps the CAN id (a warning), the others have theirs
        bus_b.channel_id = None
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        a = self.routes(tplan, "ZoneA")
        self.assertEqual((a["BusA/Extra", "CAN->ETH"].header_id, a["BusB/Extra", "CAN->ETH"].header_id),
                         (0x00010102, 0x102))
        self.assertTrue(any("keep the CAN id as header id" in w and "ZoneA/BusB (no channel id)" in w
                            for w in tplan.warnings), tplan.warnings)
        # without channel ids: an error as before, and a warning that names the buses
        bus_a.channel_id = None
        tplan = make_topology_plan(self.cfg)
        self.assertTrue(any("header id 0x00000102" in e for e in tplan.errors), tplan.errors)
        self.assertTrue(any("from two CAN buses" in w and "Extra (ZoneA/BusB: no channel id)" in w
                            for w in tplan.warnings), tplan.warnings)

    def test_channel_choice_backup_bus(self):
        """The same message from two CAN buses of one ECU to one node: one PDU per bus (<channel id><CAN id>); a use
        without a source and without channel id (Com RX at the receiver) gets no id of its own; one source: its
        channel id all the same (the user's rule: always)."""
        from ecucstudio.gateway.planner import IdUser, channel_choice, channel_gaps
        link = ("Zone", "Hpc")
        a = IdUser(link, 0x20D, "Brake", 8, 2, "ra", "Zone/BusA", "Zone/BusA")
        b = IdUser(link, 0x20D, "Brake", 8, 7, "rb", "Zone/BusB", "Zone/BusB")
        rx = IdUser(link, 0x20D, "Brake", 8, None, ("Zone", "Hpc", "Brake"), "Hpc Com", "")
        chosen, missing = channel_choice([a, b, rx])
        self.assertEqual((chosen["ra"][0], chosen["rb"][0], missing), (0x0002020D, 0x0007020D, []))
        self.assertNotIn(("Zone", "Hpc", "Brake"), chosen)
        self.assertEqual(channel_choice([a, rx]), ({"ra": (0x0002020D, "channel 2 + CAN id")}, []))     # always
        b.channel = None                    # a bus without channel id keeps the CAN id (a warning)
        self.assertEqual(channel_choice([a, b]), ({"ra": (0x0002020D, "channel 2 + CAN id")}, []))
        self.assertEqual(channel_gaps([a, b, rx]), ["Zone/BusB (no channel id)", "Hpc Com (no channel id)"])
        a.channel = None                    # nobody has one: the CAN id twice on the link is a clash
        self.assertEqual(channel_choice([a, b]), ({}, ["Brake (Zone/BusA: no channel id)",
                                                       "Brake (Zone/BusB: no channel id)"]))
        self.assertEqual(channel_gaps([a, b]), [])

    def test_handled_by_gateway_or_app(self):
        """First column of the route table: who handles each message. The network file says which messages the
        ECU's software (Com) uses ('app') and which ones no Ethernet node needs ('ethernet': false)."""
        from ecucstudio.gateway import paths, planner, report
        bus = self.cfg.ecus[0].gateway.buses[0]                 # ZoneA / BusA
        bus.messages = {"Extra": {"ethernet": False, "app": ["Node"],
                                  "reason": "not needed on Ethernet: Com of Node in ZoneA (App)"},
                        "Wheel": {"app": ["Node"]}}
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        a = self.routes(tplan, "ZoneA")
        role = {k: planner.handled_by(r) for k, r in a.items()}
        self.assertEqual(role["BusA/Extra", "CAN->ETH"], planner.APP)              # only the software: no route
        self.assertFalse(a["BusA/Extra", "CAN->ETH"].enabled)
        self.assertEqual(role["BusA/Wheel", "CAN->ETH"], planner.GATEWAY_APP)      # routed and used by Com
        self.assertIn("also received by the software (Com) of Node", a["BusA/Wheel", "CAN->ETH"].notes)
        self.assertEqual(role["BusA/EngineData", "CAN->ETH"], planner.GATEWAY)
        self.assertEqual(role["BusB/EngineData", "ETH->CAN"], planner.GATEWAY_CAN)  # fed from BusA (CAN->CAN)
        rows = {(row[3], row[4], row[2]): row for row in report.route_rows(tplan.plans["ZoneA"])}
        self.assertEqual(rows["BusA", "Extra", "CAN->ETH"][0], planner.APP)
        self.assertEqual(report.COLUMNS[0], "Handled by")
        # the message report does not list a message of the software as 'not routed'
        rep = paths.report_of_topology(tplan)
        self.assertFalse(any(x[1] == "Extra" and x[2] == "ZoneA" for x in rep.not_routed), rep.not_routed)

    def test_every_ecu_and_signals_in_the_report(self):
        """Page 4 '<All ECUs>' (target zonal.ALL): every ECU is generated, one report; signals can be searched."""
        from ecucstudio.gateway import dbcread, paths, routing_table, zonal
        t = self.cfg
        t.target = zonal.ALL
        self.assertEqual(zonal.generate_names(t), ["ZoneA", "ZoneB"])
        self.assertEqual(zonal.missing(t), "")
        p = zonal.planning_config(t, {})
        self.assertEqual([(e.name, e.generate) for e in p.ecus], [("ZoneA", True), ("ZoneB", True)])
        tplan = make_topology_plan(p, {}, {})
        res = dict(generate_topology(tplan))
        self.assertEqual(sorted(res), ["ZoneA", "ZoneB"])
        self.assertTrue(all(os.path.isfile(r.output) for r in res.values()))
        rep = paths.report_of_topology(tplan)
        wheel = next(x for x in rep.paths if x.names == "Wheel")
        self.assertEqual(wheel.signals, ["WheelSpeed"])
        stem = os.path.join(self.tmp, "network")
        with open(stem + "_message_paths.csv", encoding="utf-8-sig") as fh:
            head = fh.readline()
        self.assertTrue(head.rstrip().endswith("Signals"), head)
        with open(stem + "_message_paths.html", encoding="utf-8") as fh:
            self.assertIn("<span hidden> WheelSpeed</span>", fh.read())        # the filter finds the signal
        # routing table overview: signal names of each row's messages
        dbs = {os.path.abspath(b.dbc): dbcread.load(b.dbc) for e in t.ecus for b in e.gateway.buses}
        ov = zonal.overview(t, routing_table.read(t.routing_table), dbs)
        self.assertEqual(len(ov.search), len(ov.paths))
        self.assertIn("EngTemp", ov.search[0])                  # row 0: EngineData (message row)
        # one ECU again
        t.target = "ZoneB"
        self.assertEqual(zonal.generate_names(t), ["ZoneB"])
        self.assertEqual([e.generate for e in zonal.planning_config(t, {}).ecus], [False, True])

    def test_canoe_test_module(self):
        """capl_test.py: one test case per route of the target ECU, CANoe plays the other nodes."""
        import re
        from ecucstudio.gateway import capl_test
        tplan = make_topology_plan(self.cfg)
        path = os.path.join(self.tmp, "ZoneA_canoe_test.can")
        macs = {"ZoneA": "02-00-00-00-00-0a", "ZoneB": "020000000000B", "Central": "02:00:00:00:00:01"}
        tm = capl_test.write_test_module(tplan.plans["ZoneA"], path, macs)
        self.assertEqual(tm.problems, ["MAC address of ZoneB unknown (Ethernet node table): set gNodeMac"])
        self.assertEqual(tm.counts, {"CAN -> ETH": 3, "ETH -> CAN": 1, "CAN -> CAN": 1, "signal": 0, "negative": 2})
        self.assertEqual(tm.buses, ["BusA", "BusB"])
        self.assertEqual([(s.ip, s.port, s.label) for s in tm.socks],
                         [("10.0.9.3", 41300, "ZoneB"), ("10.0.9.1", 41100, "Central")])
        self.assertEqual([(x.name, x.mac) for x in tm.nodes], [("ZoneB", ""), ("Central", "02:00:00:00:00:01")])
        with open(path, "rb") as fh:
            raw = fh.read()
        self.assertIn(b"\r\n", raw)
        text = raw.decode("cp1252")
        self.assertEqual(text.count("{"), text.count("}"))
        self.assertNotIn("{{", text.replace("{{ ", ""))
        names = re.findall(r"^testcase (TC\d\w+)\(\)", text, re.M)
        self.assertEqual(len(names), 7)
        # all in MainTest, run only when their CAN buses have a CANoe network
        self.assertEqual(sorted(names), sorted(re.findall(r"^  if \(BusesOk\(0x\w+\)\) (TC\w+)\(\); else Skip", text,
                                                          re.M)))
        # raw Ethernet: ECU address, VLAN (untagged here), R-TAG, no socket of CANoe's TCP/IP stack
        for line in ("const dword kEcuIp = 0x0A000902;", 'char  kEcuMac[18] = "02:00:00:00:00:0A";',
                     "const int   kVlanId = -1;", "const int   kRTag = 1;",
                     "dword gNodeIp[2] = { 0x0A000903, 0x0A000901 };", "const dword kFakeIp = 0x0A0009FA;"):
            self.assertIn(line, text)
        self.assertNotIn("UdpOpen", text)
        # Wheel goes to ZoneB and Central: both receive sockets must see it (mask 0x3), within 5 ms
        self.assertIn("CheckCanToEth(2, 0, 0x101, 0, 0, 8, 0x00000101, 0x3, 5,", text)
        # Door comes from ZoneB: sent from ZoneB's socket to ZoneA's port, within 10 ms
        self.assertIn("CheckEthToCan(4, 0, 41200, 0x00000200, 8, 10,", text)
        self.assertIn("if (BusesOk(0x3)) TC005_CanToCan_BusA_EngineData(); else Skip(", text)   # needs BusA + BusB
        # negative: an unknown header id and an unknown sender address give no CAN frame
        self.assertIn("CheckNoCan(6, 0, 0, 41200, 0x00FFFFFE, 8,", text)
        self.assertIn("CheckNoCan(7, 0, 1, 41200, 0x00000200, 8,", text)
        # signal routes: a target ECU with a Com signal gateway inside
        from ecucstudio.gateway.planner import make_plan
        from tests.test_gateway_routing_table import RoutingTableTest
        rt = RoutingTableTest()
        rt.setUp()
        try:
            tm = capl_test.build(make_plan(rt.config()))
            self.assertEqual(tm.counts["signal"], 2)
            text = capl_test.capl_text(tm)
            self.assertIn("CheckSignal(0, 0x100, 0, 0, 8, 0, 16, 1,", text)
        finally:
            rt.tearDown()

    def test_canoe_test_message_without_route(self):
        """CANoe test: a CAN message the gateway does not send on Ethernet is sent on CAN, its data pattern must not
        come out on Ethernet (negative test); with a VLAN the frames carry its tag."""
        from ecucstudio.gateway import capl_test
        self.cfg.ecus[0].gateway.buses[0].messages = {"Extra": {"enabled": False}}
        tplan = make_topology_plan(self.cfg)
        tm = capl_test.build(tplan.plans["ZoneA"], {"ZoneA": "02:00:00:00:00:0A"})
        tm.vlan = 20
        text = capl_test.capl_text(tm)
        self.assertIn("CheckNoEth(", text)
        self.assertIn("BusA/Extra 0x102 (no route to Ethernet) -> not on Ethernet", text)
        self.assertIn("const int   kVlanId = 20;", text)

    def test_same_can_id_other_length_one_pdu(self):
        """ETH -> CAN, the same CAN id from the HPC with 8 bytes on one bus and 16 on two others. The length does not
        count: BusS (T0..T7) and BusC (T0..T15) are one Ethernet PDU of 16 bytes (the 8-byte bus gets the first 8:
        CanIf truncates). BusP puts T0 on 16 bits where the others have T0 and T1: a clash, an Ethernet PDU of its own
        (no channel id: an error), until the user chooses 1:N anyway. The CANoe test expects each bus with its own
        length."""
        from ecucstudio.gateway import capl_test, zonal
        from ecucstudio.gateway.base import Base
        t = self.tmp

        def bus(name, length, wide=False):
            sigs = _sigs("Seat", *[f"T{i}" for i in range(length)])
            if wide:
                sigs = [("T0", 0, 16, "Seat")] + sigs[2:]
            return _dbc(t, name, ["ZoneC", "Seat"], [(746, "TempInfo", length, "ZoneC", sigs)])
        cfg = TopologyConfig(name="len", one_socket=True, default_peer="Central", target="ZoneC")
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        g = GatewayConfig(output=os.path.join(t, "ZoneC_Gateway.arxml"), ecu="ZoneC",
                          buses=[BusInput(dbc=bus("BusS", 8), node="ZoneC"), BusInput(dbc=bus("BusC", 16), node="ZoneC"),
                                 BusInput(dbc=bus("BusP", 16, wide=True), node="ZoneC")])
        cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400, gateway=g))
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(len(tp.errors), 1, tp.errors)
        self.assertIn("not 1:N with BusC/TempInfo: signal layout clash: BusC T0 0|8 / BusP T0 0|16 on bits 0-7, "
                      "BusC T1 8|8 / BusP T0 0|16 on bits 8-15", tp.errors[0])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        s, c, p = r["BusS/TempInfo"], r["BusC/TempInfo"], r["BusP/TempInfo"]
        self.assertIsNone(c.fanout_of)
        self.assertIs(s.fanout_of, c)
        self.assertIsNone(p.fanout_of)
        self.assertTrue(p.fanout_conflict.startswith("signal layout clash"), p.fanout_conflict)
        self.assertIn("1:N with another length: the Ethernet PDU has 16 bytes, BusS gets the first 8 "
                      "(CanIf truncates)", s.notes)
        self.assertTrue(any(w.startswith("[ZoneC] ETH -> CAN 1:N with another length: BusS/TempInfo 8 of 16")
                            for w in tp.warnings), tp.warnings)
        plan = tp.plans["ZoneC"]
        group = zonal.fanout_group(plan, next(r for r in plan.routes if r.key == "BusC/TempInfo"))
        self.assertEqual([r.bus.name for r in group], ["BusS", "BusC", "BusP"])
        zonal.set_fanout(cfg, "ZoneC", group, True)                       # the user checked the DBC files
        self.assertEqual(g.buses[0].messages, {"TempInfo": {"fanout": True}})
        tp = make_topology_plan(zonal.planning_config(TopologyConfig.from_dict(cfg.to_dict())))
        self.assertEqual(tp.errors, [])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        s, c, p = r["BusS/TempInfo"], r["BusC/TempInfo"], r["BusP/TempInfo"]
        self.assertIsNone(c.fanout_of)                                     # the longest bus keeps the Ethernet PDU
        self.assertIs(s.fanout_of, c)
        self.assertIs(p.fanout_of, c)
        self.assertEqual([x.header_id for x in (s, c, p)], [0x2EA] * 3)
        self.assertIn("1:N with another length (chosen): the Ethernet PDU has 16 bytes, BusS gets the first 8 "
                      "(CanIf truncates)", s.notes)
        self.assertIn("1:N although the signal layout differs from BusC in the DBC files", p.notes)
        self.assertIn("1:N although the signal layout differs from BusP in the DBC files", s.notes)
        self.assertTrue(any(w.startswith("[ZoneC] ETH -> CAN 1:N: the DBC files define another signal layout on 2 "
                                         "bus(es) (BusP/TempInfo, BusS/TempInfo)") for w in tp.warnings), tp.warnings)
        res = dict(generate_topology(tp))
        out = Base(res["ZoneC"].output)
        eth = next(e for path, e in out.by_path.items() if path.endswith("/TempInfo_oBusC_Eth"))
        self.assertEqual(eth.findtext("{http://autosar.org/schema/r4.0}LENGTH"), "16")
        maps = [out.ref(m, "SOURCE-I-PDU-REF") for m in out.root.iter("{http://autosar.org/schema/r4.0}I-PDU-MAPPING")
                if "TempInfo" in out.refs(m, "TARGET-I-PDU-REF")[0]]
        self.assertEqual((len(maps), len(set(maps))), (3, 1))
        text = capl_test.capl_text(capl_test.build(tp.plans["ZoneC"]))
        self.assertIn(", 0x2EA, 0, 8);", text)                             # BusS: 8 bytes expected
        self.assertIn("0x000002EA, 16,", text)                              # one datagram of 16 bytes
        # generated again over the previous file: the same Ethernet PDU name every time (no "_1" added), all kept;
        # a name that older versions let grow ("_1_1") becomes the clean one again
        for grown in (False, False, True):
            if grown:
                with open(g.output, encoding="utf-8") as fh:
                    text = fh.read().replace("TempInfo_oBusC_Eth", "TempInfo_oBusC_Eth_1_1")
                with open(g.output, "w", encoding="utf-8") as fh:
                    fh.write(text)
            tp = make_topology_plan(zonal.planning_config(cfg))
            self.assertEqual(tp.errors, [])
            rs = [x for x in tp.plans["ZoneC"].routes if x.message.name == "TempInfo"]
            self.assertEqual({(x.eth_pdu, x.eth_pt_name, x.change) for x in rs},
                             {("TempInfo_oBusC_Eth", "TempInfo_oBusC_Eth_PT", "kept")})
            generate_topology(tp)
        # back to automatic: the error again
        zonal.set_fanout(cfg, "ZoneC", group, None)
        self.assertEqual(g.buses[0].messages, {})
        self.assertEqual(len(make_topology_plan(zonal.planning_config(cfg)).errors), 1)

    def test_same_can_id_layout_rule(self):
        """The user's rule for copies of one CAN id the HPC sends to several buses of a zonal ECU: 1. compare the bit
        layouts of the whole DBC frames; 2. on a clash compare only the signals the receivers of each bus read; 3.
        names, signedness, value types and signals only one copy has do not count; 4. two signals on the same bits
        must have the same start bit, length and byte order. A copy that clashes gets an Ethernet PDU of its own (the
        same header id twice on the link: an error without channel ids). With a channel id on every bus (the user's
        later rule): no 1:N, an Ethernet PDU per bus, header id <channel id><CAN id>."""
        from ecucstudio.gateway import dbcread, planner, zonal
        sig = lambda name, start, length, intel=True, mux=(): dbcread.Signal(name, start, length, intel, mux_ids=mux)
        self.assertEqual(planner.signal_bits(sig("M", 7, 16, False)), frozenset(range(16)))     # Motorola 7|16
        self.assertEqual(planner.signal_bits(sig("M", 15, 4, False)), frozenset({15, 14, 13, 12}))
        self.assertEqual(planner.signal_bits(sig("M", 4, 6, False)), frozenset({4, 3, 2, 1, 0, 15}))
        self.assertEqual(planner.layout_clashes([sig("A", 0, 8)], [sig("B", 0, 8)]), [])           # names do not count
        self.assertEqual(planner.layout_clashes([sig("A", 0, 8)], [sig("A", 8, 8)]), [])           # other bits
        self.assertEqual(len(planner.layout_clashes([sig("A", 0, 8)], [sig("A", 4, 8)])), 1)       # overlap
        self.assertEqual(len(planner.layout_clashes([sig("A", 0, 8)], [sig("A", 7, 8, False)])), 1)  # byte order
        self.assertEqual(planner.layout_clashes([sig("A", 0, 8, mux=(1,))], [sig("B", 0, 4, mux=(2,))]), [])
        t = self.tmp
        x = "Vector__XXX"                                       # no receiver
        _dbc(t, "BusS", ["ZoneC", "Seat"], [(746, "TempInfo", 8, "ZoneC", [("T0", 0, 8, "Seat"), ("T1", 8, 8, "Seat")])])
        # BusC: other names, a signal only it has (T3), and Spare on T1's bits that nobody on BusC reads
        _dbc(t, "BusC", ["ZoneC", "Seat"], [(746, "TempInfo", 8, "ZoneC", [("Temp0", 0, 8, "Seat"), ("Spare", 8, 16, x),
                                                                           ("T3", 24, 8, "Seat")])])
        # BusP: T0 on 16 bits, read by Seat: a clash with T0 / T1 of BusS
        _dbc(t, "BusP", ["ZoneC", "Seat"], [(746, "TempInfo", 8, "ZoneC", [("T0", 0, 16, "Seat")])])
        cfg = TopologyConfig(name="rule", one_socket=True, default_peer="Central", target="ZoneC")
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        g = GatewayConfig(output=os.path.join(t, "ZoneC_Gateway.arxml"), ecu="ZoneC",
                          buses=[BusInput(dbc=os.path.join(t, f"{b}.dbc"), node="ZoneC")
                                 for b in ("BusS", "BusC", "BusP")])
        cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400, gateway=g))
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertTrue(any("header id 0x000002EA" in e and "BusP/TempInfo" in e for e in tp.errors), tp.errors)
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        s, c, p = r["BusS/TempInfo"], r["BusC/TempInfo"], r["BusP/TempInfo"]
        self.assertIsNone(s.fanout_of)
        self.assertIs(c.fanout_of, s)
        self.assertIn("1:N with BusS/TempInfo: signals no receiver reads clash (BusS T1 8|8 / BusC Spare 8|16 on bits 8-15): "
                      "one PDU all the same", c.notes)
        self.assertIsNone(p.fanout_of)
        self.assertEqual(p.fanout_reason, "not 1:N with BusS/TempInfo: signal layout clash: BusS T0 0|8 / BusP T0 "
                                          "0|16 on bits 0-7, BusS T1 8|8 / BusP T0 0|16 on bits 8-15")
        self.assertTrue(any("1 bus(es) get an Ethernet PDU of their own" in i and "BusP/TempInfo" in i
                            for i in tp.infos), tp.infos)
        # the receiver of BusC reads Spare too: a clash there as well, BusC gets its own PDU
        _dbc(t, "BusC", ["ZoneC", "Seat"], [(746, "TempInfo", 8, "ZoneC", [("Temp0", 0, 8, "Seat"),
                                                                           ("Spare", 8, 16, "Seat")])])
        tp = make_topology_plan(zonal.planning_config(cfg))
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertEqual([r[f"{b}/TempInfo"].fanout_of for b in ("BusS", "BusC", "BusP")], [None] * 3)
        # BusP's T0 read by nobody: no clash among the signals read (BusP has none), one PDU for all three
        _dbc(t, "BusP", ["ZoneC", "Seat"], [(746, "TempInfo", 8, "ZoneC", [("T0", 0, 16, x), ("Other", 40, 8, "Seat")])])
        _dbc(t, "BusC", ["ZoneC", "Seat"], [(746, "TempInfo", 8, "ZoneC", [("Temp0", 0, 8, "Seat")])])
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertEqual([r[f"{b}/TempInfo"].header_id for b in ("BusS", "BusC", "BusP")], [0x2EA] * 3)
        # a channel id on every bus: no layout compare, an Ethernet PDU per bus, <channel id><CAN id>
        for b, ch in zip(g.buses, (1, 2, 3)):
            b.channel_id = ch
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertEqual([(r[f"{b}/TempInfo"].fanout_of, r[f"{b}/TempInfo"].header_id) for b in ("BusS", "BusC", "BusP")],
                         [(None, 0x000102EA), (None, 0x000202EA), (None, 0x000302EA)])
        self.assertEqual(r["BusS/TempInfo"].fanout_reason, f"{planner.PER_BUS}: also on BusC, BusP")
        self.assertTrue(any("an Ethernet PDU per bus" in i for i in tp.infos), tp.infos)

    def test_same_can_id_motorola_copy_with_more_signals(self):
        """Motorola message, the copy on one bus has two more signals on bits the other copy leaves free, every other
        signal with the same start bit and length (CANdb++ shows the LSB, the DBC file keeps the MSB): one PDU."""
        from ecucstudio.gateway import zonal

        def msb(lsb, n):                    # the DBC start bit of a Motorola signal from its LSB
            for _ in range(n - 1):
                lsb = lsb - 15 if lsb % 8 == 7 else lsb + 1
            return lsb
        t = self.tmp
        common = [("Crc", 0, 8), ("Alive", 8, 4), ("Sys", 12, 3), ("PctValid", 27, 1), ("Pct", 28, 12), ("Gear", 32, 3),
                  ("GearValid", 35, 1), ("Mode", 36, 3), ("ModeValid", 39, 1), ("Drv", 41, 3), ("Req", 44, 2)]
        more = [("PedalFault", 46, 1), ("SysFault", 52, 4)]
        for name, sigs in (("BusS", common), ("BusR", common + more)):
            text = 'VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ZoneC Rcv\n\nBO_ 217 DrvStatus: 8 ZoneC\n'
            text += "".join(f' SG_ {s} : {msb(lsb, n)}|{n}@0+ (1,0) [0|0] "" Rcv\n' for s, lsb, n in sigs)
            text += f'\nBA_DEF_ "DBName" STRING ;\nBA_DEF_DEF_ "DBName" "";\nBA_ "DBName" "{name}";\n'
            with open(os.path.join(t, f"{name}.dbc"), "w", encoding="utf-8") as fh:
                fh.write(text)
        cfg = TopologyConfig(name="moto", one_socket=True, default_peer="Central", target="ZoneC")
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        g = GatewayConfig(output=os.path.join(t, "ZoneC_Gateway.arxml"), ecu="ZoneC",
                          buses=[BusInput(dbc=os.path.join(t, f"{b}.dbc"), node="ZoneC") for b in ("BusS", "BusR")])
        cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400, gateway=g))
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertIs(r["BusR/DrvStatus"].fanout_of, r["BusS/DrvStatus"])
        self.assertEqual((r["BusS/DrvStatus"].header_id, r["BusR/DrvStatus"].header_id), (0xD9, 0xD9))
        g.buses[0].channel_id, g.buses[1].channel_id = 1, 2        # with channel ids: a PDU per bus
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertEqual((r["BusS/DrvStatus"].header_id, r["BusR/DrvStatus"].header_id), (0x000100D9, 0x000200D9))

    def test_same_can_id_the_odd_copy_gets_its_own_pdu(self):
        """Four copies of one Motorola message; BusC (first in the bus order) has PedalFault on bit 40 and Park 46|2 where
        BusP / BusR have PedalFault 46|1 (CANdb++ start bits): BusC clashes with BusP and BusR on bit 46, BusS (fewer
        signals) fits both groups. The copies that fit together share one PDU (BusS stays with BusP and BusR), BusC
        gets one of its own; the remark names the bit both use, with the start bits as CANdb++ shows them."""
        from ecucstudio.gateway import dbcread, planner, zonal

        def msb(lsb, n):
            for _ in range(n - 1):
                lsb = lsb - 15 if lsb % 8 == 7 else lsb + 1
            return lsb
        t = self.tmp
        common = [("Crc", 0, 8), ("Alive", 8, 4), ("Sys", 12, 3), ("PctValid", 27, 1), ("Pct", 28, 12), ("Gear", 32, 3),
                  ("GearValid", 35, 1), ("Mode", 36, 3), ("ModeValid", 39, 1), ("Drv", 41, 3), ("Req", 44, 2)]
        more = [("PedalFault", 46, 1), ("SysFault", 52, 4)]
        odd = [("PedalFault", 40, 1), ("Park", 46, 2), ("SysFault", 52, 4)]
        layouts = (("BusC", common + odd), ("BusP", common + more), ("BusS", common), ("BusR", common + more))
        for name, sigs in layouts:
            text = 'VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ZoneC Rcv\n\nBO_ 217 DrvStatus: 8 ZoneC\n'
            text += "".join(f' SG_ {s} : {msb(lsb, n)}|{n}@0+ (1,0) [0|0] "" Rcv\n' for s, lsb, n in sigs)
            text += f'\nBA_DEF_ "DBName" STRING ;\nBA_DEF_DEF_ "DBName" "";\nBA_ "DBName" "{name}";\n'
            with open(os.path.join(t, f"{name}.dbc"), "w", encoding="utf-8") as fh:
                fh.write(text)
        park = next(s for s in dbcread.load(os.path.join(t, "BusC.dbc")).messages[0].signals if s.name == "Park")
        self.assertEqual((park.start, planner.display_start(park)), (47, 46))      # DBC file / CANdb++
        cfg = TopologyConfig(name="odd", one_socket=True, default_peer="Central", target="ZoneC")
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        g = GatewayConfig(output=os.path.join(t, "ZoneC_Gateway.arxml"), ecu="ZoneC",
                          buses=[BusInput(dbc=os.path.join(t, f"{b}.dbc"), node="ZoneC")
                                 for b in ("BusC", "BusP", "BusS", "BusR")])
        cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400, gateway=g))
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertTrue(any("header id 0x000000D9" in e for e in tp.errors), tp.errors)    # no channel ids
        r = {x.key.split("/")[0]: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertIsNone(r["BusP"].fanout_of)                  # the first bus of the group owns the PDU
        self.assertIs(r["BusS"].fanout_of, r["BusP"])
        self.assertIs(r["BusR"].fanout_of, r["BusP"])
        self.assertIsNone(r["BusC"].fanout_of)
        self.assertEqual(r["BusC"].fanout_reason, "not 1:N with BusP/DrvStatus: signal layout clash: BusP PedalFault "
                                                  "46|1 / BusC Park 46|2 on bit 46")
        self.assertEqual(r["BusP"].fanout_reason, "")
        # without the odd copy: one PDU, the CAN id
        odd, g.buses = g.buses[0], g.buses[1:]
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual([x.header_id for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"], [0xD9] * 3)
        # the user's later rule, a channel id on every bus: an Ethernet PDU per bus whatever the layouts
        g.buses = [odd] + g.buses
        for b, ch in zip(g.buses, (2, 3, 5, 8)):
            b.channel_id = ch
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = {x.key.split("/")[0]: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertEqual([(r[b].fanout_of, r[b].header_id) for b in ("BusC", "BusP", "BusS", "BusR")],
                         [(None, 0x000200D9), (None, 0x000300D9), (None, 0x000500D9), (None, 0x000800D9)])

    def test_eth_to_can_fed_by_the_com_of_another_ecu(self):
        """ZoneA's merged software sends Lock on Ethernet (Com TX, the copy of an old bus with channel 4); ZoneB's
        gateway routes it to BusC (channel 3) and ZoneB's merged software receives it too (the copy of an old bus with
        channel 7). ZoneA sends one PDU: the gateway route and the Com RX of ZoneB are that PDU, its header id
        (<channel id><CAN id> of ZoneA's Com, the old bus of the copy it sends)."""
        _dbc(self.tmp, "BusC", ["ZoneB", "Body"], [
            (257, "Wheel", 8, "ZoneB", _sigs("Body", "WheelSpeed")),
            (258, "Extra", 8, "ZoneB", _sigs("Body", "ExtraSig")),
            (768, "BodyInfo", 8, "ZoneB", _sigs("Body", "Speed", "Spare")),
            (512, "Door", 8, "Body", _sigs("ZoneB", "DoorState")),
            (592, "Lock", 8, "ZoneB", _sigs("Body", "LockState"))])
        zone_a, zone_b = self.cfg.ecus
        bus_c = zone_b.gateway.buses[0]
        bus_c.channel_id = 3
        bus_c.messages = {"Lock": {"eth_peer": "ZoneA"}}
        zone_a.com = [{"message": "Lock", "direction": "TX", "bus": "OldLock", "can_id": "0x250", "length": 8,
                       "channel": 4, "peers": ["ZoneB"]}]
        zone_b.com = [{"message": "Lock", "direction": "RX", "bus": "OldBody", "can_id": "0x250", "length": 8,
                       "channel": 7, "peers": ["ZoneA"]}]
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        r = self.routes(tplan, "ZoneB")["BusC/Lock", "ETH->CAN"]
        self.assertEqual((r.peers, r.header_id), (["ZoneA"], 0x00040250))  # one PDU: ZoneA's channel, not BusC's
        self.assertEqual(tplan.com_ids[("ZoneA", "ZoneB", "Lock")][0], 0x00040250)
        self.assertIs(tplan.com_shared[("ZoneB", "Lock")], r)                   # one PDU at ZoneB
        # the CAN id also on BusA (channel 1, another PDU ZoneA sends): ZoneB takes the one of the same message
        _dbc(self.tmp, "BusA", ["ZoneA", "Engine"], [
            (256, "EngineData", 8, "Engine", _sigs("ZoneA", "EngSpeed", "EngTemp")),
            (257, "Wheel", 8, "Engine", _sigs("ZoneA", "WheelSpeed")),
            (258, "Extra", 8, "Engine", _sigs("ZoneA", "ExtraSig")),
            (512, "Door", 8, "ZoneA", _sigs("Engine", "DoorState")),
            (592, "Lock2", 8, "Engine", _sigs("ZoneA", "Lock2Sig"))])
        zone_a.gateway.buses[0].channel_id = 1
        tplan = make_topology_plan(self.cfg)
        self.assertEqual(tplan.errors, [])
        r = self.routes(tplan, "ZoneB")["BusC/Lock", "ETH->CAN"]
        self.assertEqual(r.header_id, 0x00040250)                               # what ZoneA sends, not channel 3
        self.assertEqual(tplan.com_ids[("ZoneA", "ZoneB", "Lock")][0], 0x00040250)
        self.assertEqual(self.routes(tplan, "ZoneA")["BusA/Lock2", "CAN->ETH"].header_id, 0x00010250)
        self.assertIs(tplan.com_shared[("ZoneB", "Lock")], r)

    def test_zone_to_zone_one_pdu_to_several_buses(self):
        """One zonal ECU sends a CAN id that another one puts on three CAN buses (all with channel ids): the sender
        sends one Ethernet PDU, so the receiver forwards it 1:N (not an Ethernet PDU per bus as for the HPC), header id
        <channel id><CAN id> of the bus the frame comes from: the sender's gateway bus (message row of the routing
        table), or the old bus of its Com TX (a node merged into it)."""
        from ecucstudio.gateway import zonal
        t = self.tmp
        paths = [_dbc(t, b, ["ZoneA", "R" + b], [(0x0EA, "Height", 8, "ZoneA", _sigs("R" + b, "H")),
                                                 (0x439, "Amb", 8, "ZoneA", _sigs("R" + b, "A"))])
                 for b in ("BusA", "BusB", "BusD")]
        c = _dbc(t, "BusC", ["ZoneB", "Sensor"], [(0x0EA, "Height", 8, "Sensor", _sigs("ZoneB", "H"))])

        def plan(rows, com_b=None, a_over=None):
            table = ""
            if rows:
                table = os.path.join(t, "fan.csv")
                with open(table, "w", newline="", encoding="utf-8") as fh:
                    w = csv.writer(fh, delimiter=";")
                    w.writerow(HEADER[:7] + ["BusA", "BusB", "BusC", "BusD"] + HEADER[11:])
                    w.writerows(rows)
            cfg = TopologyConfig(name="fan", one_socket=True, routing_table=table, default_peer="Central")
            cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
            ga = GatewayConfig(output=os.path.join(t, "ZoneA_Gateway.arxml"), ecu="ZoneA",
                               buses=[BusInput(dbc=p, node="ZoneA", channel_id=ch, messages=dict(a_over or {}))
                                      for p, ch in zip(paths, (1, 2, 4))])
            gb = GatewayConfig(output=os.path.join(t, "ZoneB_Gateway.arxml"), ecu="ZoneB",
                               buses=[BusInput(dbc=c, node="ZoneB", channel_id=3)])
            eb = EcuNode(name="ZoneB", ip="10.0.9.3", tx_port=41300, gateway=gb)
            eb.com = com_b or []
            cfg.ecus += [EcuNode(name="ZoneA", ip="10.0.9.2", tx_port=41200, gateway=ga), eb]
            tp = make_topology_plan(zonal.planning_config(cfg))
            self.assertEqual(tp.errors, [])
            return tp, {x.key: x for x in tp.plans["ZoneA"].enabled_routes if x.direction == "ETH->CAN"}
        # ZoneB's gateway: BusC/Height to BusA, BusB and BusD of ZoneA (one message row)
        tp, r = plan([["0", "", "Height", "CAN_FD", "0xEA", "0", "0", "D", "D", "S", "D", "", "Height", "CAN_FD",
                       "0xEA"]])
        src = next(x for x in tp.plans["ZoneB"].enabled_routes if x.key == "BusC/Height")
        self.assertEqual(src.header_id, 0x000300EA)                             # BusC: channel 3
        self.assertEqual([(r[f"{b}/Height"].fanout_of, r[f"{b}/Height"].header_id) for b in ("BusA", "BusB", "BusD")],
                         [(None, 0x000300EA), (r["BusA/Height"], 0x000300EA), (r["BusA/Height"], 0x000300EA)])
        # ZoneB's merged software sends Amb (Com TX, old bus with channel 5) to ZoneA, which puts it on its buses
        tp, r = plan([], [{"message": "Amb", "direction": "TX", "bus": "OldBody", "can_id": "0x439", "length": 8,
                           "channel": 5, "peers": ["ZoneA"]}], {"Amb": {"eth_peer": "ZoneB"}})
        self.assertEqual(tp.com_ids[("ZoneB", "ZoneA", "Amb")][0], 0x00050439)
        self.assertEqual([(r[f"{b}/Amb"].fanout_of, r[f"{b}/Amb"].header_id) for b in ("BusA", "BusB", "BusD")],
                         [(None, 0x00050439), (r["BusA/Amb"], 0x00050439), (r["BusA/Amb"], 0x00050439)])
        self.assertFalse(any(r[f"{b}/Amb"].fanout_conflict for b in ("BusA", "BusB", "BusD")))
        # the same from the HPC (no eth_peer): an Ethernet PDU per bus, the channel of the bus it goes to
        tp, r = plan([], [{"message": "Amb", "direction": "TX", "bus": "OldBody", "can_id": "0x439", "length": 8,
                           "channel": 5, "peers": ["Central"]}])
        self.assertEqual([(r[f"{b}/Amb"].fanout_of, r[f"{b}/Amb"].header_id) for b in ("BusA", "BusB", "BusD")],
                         [(None, 0x00010439), (None, 0x00020439), (None, 0x00040439)])

    def test_com_rx_on_the_gateway_pdu_by_layout(self):
        """The HPC sends a CAN id that the zonal ECU's gateway routes to a CAN bus (8 bytes) and the software of a node
        merged into it receives (Com RX, the old DBC copy: another name, 12 bytes). No channel ids: the layout rule (no
        clash: one Ethernet PDU, 1:N ETH -> CAN + Com RX, 12 bytes, the CAN bus the first 8; a clash: two PDUs).
        Channel ids: one PDU only when both have the same header id - the copy of the same CAN bus, whatever the
        layouts (a warning on a clash); the copy of another bus or of a bus without channel id: a PDU of its own with
        the header id of the old bus, which the HPC sends too (the contract lists it)."""
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.writer import contract_rows
        t = self.tmp
        _dbc(t, "BusL", ["ZoneC", "Lamp"], [(1026, "LightSet", 8, "ZoneC", [("Mode", 0, 8, "Lamp"),
                                                                            ("Level", 8, 8, "Lamp")])])

        def old(sigs):
            return _dbc(t, "OldBody", ["Gw", "BodyCtl"], [(1026, "BLightSet", 12, "Gw", sigs)])
        same = [("Mode", 0, 8, "BodyCtl"), ("Level", 8, 8, "BodyCtl"), ("Extra", 72, 8, "BodyCtl")]
        old(same)
        cfg = TopologyConfig(name="com", one_socket=True, default_peer="Central", target="ZoneC")
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        g = GatewayConfig(output=os.path.join(t, "ZoneC_Gateway.arxml"), ecu="ZoneC",
                          buses=[BusInput(dbc=os.path.join(t, "BusL.dbc"), node="ZoneC")])
        cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400, gateway=g))
        cfg.ecus[0].com = [{"message": "BLightSet", "direction": "RX", "bus": "OldBody", "can_id": "0x402",
                            "length": 12, "channel": None, "peers": ["Central"], "nodes": ["BodyCtl"]}]
        cfg.com_dbcs = [os.path.join(t, "OldBody.dbc")]
        route = lambda tp: next(x for x in tp.plans["ZoneC"].routes
                                if x.key == "BusL/LightSet" and x.direction == "ETH->CAN")
        # no channel ids: the layout rule
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = route(tp)
        self.assertIs(tp.com_shared[("ZoneC", "BLightSet")], r)
        self.assertEqual((r.header_id, r.eth_length), (0x402, 12))
        self.assertIn("Ethernet PDU of 12 bytes (Com of ZoneC receives a longer copy on it): BusL gets the first 8 "
                      "(CanIf truncates)", r.notes)
        self.assertTrue(any("longer Ethernet PDU" in w for w in tp.warnings), tp.warnings)
        # the merged node reads Mode on 16 bits where the gateway's bus has Mode and Level: two PDUs
        old([("Mode", 0, 16, "BodyCtl")])
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.com_shared, {})
        self.assertTrue(tp.com_notes[("ZoneC", "BLightSet")].startswith(
            "a PDU of its own, not the one of BusL/LightSet: signal layout clash: BusL Mode 0|8 / Com OldBody Mode "
            "0|16 on bits 0-7"), tp.com_notes)
        # channel ids: the copy of another CAN bus (channel 1, or none): a PDU of its own, the id of the old bus
        old(same)
        g.buses[0].channel_id = 8
        for ch, hid, text in ((1, 0x00010402, "channel 0x01"), (None, 0x402, "no channel id")):
            cfg.ecus[0].com[0]["channel"] = ch
            tp = make_topology_plan(zonal.planning_config(cfg))
            self.assertEqual(tp.errors, [])
            self.assertEqual(tp.com_shared, {})
            self.assertEqual(tp.com_notes[("ZoneC", "BLightSet")],
                             f"a PDU of its own, not the one of BusL/LightSet: another CAN bus (channel 0x08; the copy "
                             f"of OldBody has {text})")
            self.assertEqual(tp.com_ids.get(("Central", "ZoneC", "BLightSet"), (0x402,))[0], hid)  # else CAN id
            self.assertEqual((route(tp).header_id, route(tp).eth_length), (0x00080402, 0))
        # the copy of the same CAN bus (channel 8): one header id, one PDU (12 bytes); the contract says so
        cfg.ecus[0].com[0]["channel"] = 8
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = route(tp)
        self.assertIs(tp.com_shared[("ZoneC", "BLightSet")], r)
        self.assertEqual((r.header_id, r.eth_length), (0x00080402, 12))
        self.assertEqual(tp.com_ids[("Central", "ZoneC", "BLightSet")][0], 0x00080402)
        rows = [x for x in contract_rows(tp) if x[6] == "0x00080402"]
        self.assertEqual([(x[0], x[4], x[8], x[10]) for x in rows],
                         [("Central", 12, "ZoneC", "BusL/LightSet + Com RX (OldBody)/BLightSet")])
        self.assertFalse(any("another signal layout" in w for w in tp.warnings))
        # ... also when the layouts clash (the header id is the same): a warning
        old([("Mode", 0, 16, "BodyCtl")])
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        self.assertIs(tp.com_shared[("ZoneC", "BLightSet")], route(tp))
        self.assertTrue(any("1 Com RX PDU(s) share the gateway's Ethernet PDU of the same CAN bus" in w
                            and "ZoneC BLightSet on BusL/LightSet: signal layout clash" in w for w in tp.warnings),
                        tp.warnings)

    def test_com_rx_of_another_bus_gets_a_pdu_of_its_own(self):
        """The HPC sends a CAN id to two buses of a zonal ECU (channel ids: a PDU per bus) and a node merged into it
        receives the copy of a bus the ECU does not have (channel 1): the Com RX has a PDU of its own,
        <channel id of the old bus><CAN id>, which the HPC sends too; the copy of a bus it has: that bus's PDU."""
        from ecucstudio.gateway import zonal
        t = self.tmp
        sigs = [("Mode", 0, 8, "Lamp"), ("Level", 8, 8, "Lamp")]
        _dbc(t, "BusL", ["ZoneC", "Lamp"], [(1026, "LightSet", 8, "ZoneC", sigs)])
        _dbc(t, "BusM", ["ZoneC", "Lamp"], [(1026, "LightSet", 16, "ZoneC", sigs)])
        _dbc(t, "OldBody", ["Gw", "BodyCtl"], [(1026, "BLightSet", 12, "Gw", [("Mode", 0, 8, "BodyCtl")])])
        cfg = TopologyConfig(name="com2", one_socket=True, default_peer="Central", target="ZoneC")
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        g = GatewayConfig(output=os.path.join(t, "ZoneC_Gateway.arxml"), ecu="ZoneC",
                          buses=[BusInput(dbc=os.path.join(t, f"{b}.dbc"), node="ZoneC", channel_id=ch)
                                 for b, ch in (("BusL", 8), ("BusM", 3))])
        cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400, gateway=g))
        cfg.ecus[0].com = [{"message": "BLightSet", "direction": "RX", "bus": "OldBody", "can_id": "0x402",
                            "length": 12, "channel": 1, "peers": ["Central"], "nodes": ["BodyCtl"]}]
        cfg.com_dbcs = [os.path.join(t, "OldBody.dbc")]
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.errors, [])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        self.assertEqual([(r[k].fanout_of, r[k].header_id) for k in ("BusL/LightSet", "BusM/LightSet")],
                         [(None, 0x00080402), (None, 0x00030402)])                   # a PDU per bus
        self.assertEqual(tp.com_shared, {})
        self.assertEqual(tp.com_ids[("Central", "ZoneC", "BLightSet")][0], 0x00010402)   # the old bus
        cfg.ecus[0].com[0]["channel"] = 3
        tp = make_topology_plan(zonal.planning_config(cfg))
        self.assertEqual(tp.com_shared[("ZoneC", "BLightSet")].key, "BusM/LightSet")       # the same bus
        self.assertEqual(tp.com_ids[("Central", "ZoneC", "BLightSet")][0], 0x00030402)

    def test_pdu_collection_of_the_target_ecu(self):
        """Main window: PDU collection is set per ECU in the network file; the plan, the gateway file and the CANoe test
        follow it."""
        from ecucstudio.gateway import capl_test, zonal
        from ecucstudio.gateway.planner import CAN_TO_ETH
        col = self.cfg.ecus[0].gateway.ethernet.collection
        col.enabled, col.timeout_ms = True, 8
        back = TopologyConfig.from_dict(self.cfg.to_dict())
        self.assertEqual((back.ecus[0].gateway.ethernet.collection.enabled,
                          back.ecus[0].gateway.ethernet.collection.timeout_ms), (True, 8))
        back.target = "ZoneA"
        tplan = make_topology_plan(zonal.planning_config(back))
        self.assertEqual(tplan.errors, [])
        tx = [r for r in tplan.plans["ZoneA"].enabled_routes if r.direction == CAN_TO_ETH]
        self.assertTrue(tx and all(r.eth_send == "collect" for r in tx))
        self.assertTrue(all(not r.eth_send for r in tplan.plans["ZoneB"].routes))     # ZoneB: not switched on
        res = dict(generate_topology(tplan))
        with open(res["ZoneA"].output, encoding="utf-8") as fh:
            self.assertIn("<PDU-COLLECTION-TRIGGER>NEVER</PDU-COLLECTION-TRIGGER>", fh.read())
        path = os.path.join(self.tmp, "ZoneA_test.can")
        capl_test.write_test_module(tplan.plans["ZoneA"], path)
        with open(path, encoding="cp1252") as fh:
            text = fh.read()
        self.assertIn("PDU collection of ZoneA is on", text)
        self.assertIn(f"const dword kTimeoutEth = {capl_test.TIMEOUT_MS + 8};", text)
        self.assertIn(f", {capl_test.LAT_CAN_ETH + 8}, ", text)          # latency limit + the collection timeout

    def test_ports_are_the_port_base_of_each_node(self):
        """Main window: a node sends from and receives on its port base (also for a network file saved with two
        sockets per node): ZoneA -> Central is 41200 -> 41100, ZoneA -> ZoneB 41200 -> 41300, ZoneB -> ZoneA 41300 ->
        41200. The CANoe test plays Central and ZoneB on their port base."""
        from ecucstudio.gateway import capl_test, zonal
        from ecucstudio.gateway.planner import CAN_TO_ETH, ETH_TO_CAN
        self.cfg.one_socket = False
        tplan = make_topology_plan(zonal.planning_config(self.cfg))
        self.assertEqual(tplan.errors, [])
        sides = tplan.plans["ZoneA"].sides
        for (d, peer), port in (((CAN_TO_ETH, "Central"), 41100), ((CAN_TO_ETH, "ZoneB"), 41300),
                                ((ETH_TO_CAN, "ZoneB"), 41300)):
            self.assertEqual((sides[(d, peer)].local_port, sides[(d, peer)].remote_port), (41200, port), (d, peer))
        self.assertEqual(tplan.plans["ZoneB"].sides[(ETH_TO_CAN, "ZoneA")].remote_port, 41200)
        tm = capl_test.build(tplan.plans["ZoneA"])
        self.assertEqual([(s.ip, s.port) for s in tm.socks], [("10.0.9.3", 41300), ("10.0.9.1", 41100)])

    def test_same_can_id_from_the_hpc_is_one_message(self):
        """The HPC sends a message the zone ECU sends on three buses (same CAN id, classic and FD frames): one Ethernet
        PDU with the CAN id as header id, forwarded to every bus (1:N), although no routing table row links them. A CAN
        id the zone receives on two buses goes to the HPC twice on one link: an error (no flag is added)."""
        from ecucstudio.gateway.base import Base
        t = self.tmp

        def bus(name, fd, twice=True):
            msgs = [(420, "SeatCmd", 8, "ZoneC", _sigs("Seat", "SeatSig"))]
            if twice:
                msgs.append((400, "Twice", 8, "Seat", _sigs("ZoneC", "TwiceSig")))
            path = _dbc(t, name, ["ZoneC", "Seat"], msgs)
            if fd:                                                      # SeatCmd is a CAN FD frame there
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                text = text.replace('BA_DEF_ "DBName" STRING ;\n', (
                    'BA_DEF_ BO_ "VFrameFormat" ENUM "StandardCAN","ExtendedCAN","reserved","reserved","reserved",'
                    '"reserved","reserved","reserved","reserved","reserved","reserved","reserved","reserved",'
                    '"reserved","StandardCAN_FD","ExtendedCAN_FD";\nBA_DEF_ "DBName" STRING ;\n'))
                text = text.replace('BA_DEF_DEF_ "DBName" "";\n',
                                    'BA_DEF_DEF_ "VFrameFormat" "StandardCAN";\nBA_DEF_DEF_ "DBName" "";\n')
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text + 'BA_ "VFrameFormat" BO_ 420 14;\n')
            return path
        cfg = TopologyConfig(name="seat", one_socket=True, routing_table=self.cfg.routing_table, table_hw=True,
                             default_peer="Central")
        cfg.cross.also_to_default_peer = True
        cfg.peers.append(PeerNode(name="Central", ip="10.0.9.1", tx_port=41100))
        g = GatewayConfig(output=os.path.join(t, "ZoneC_Gateway.arxml"), ecu="ZoneC",
                          buses=[BusInput(dbc=bus("BusX", False), node="ZoneC"),
                                 BusInput(dbc=bus("BusY", True), node="ZoneC"),
                                 BusInput(dbc=bus("BusZ", True, twice=False), node="ZoneC")])
        g.options.dbc_imported = True
        cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400, gateway=g))
        tp = make_topology_plan(cfg)
        self.assertEqual(tp.errors, [
            "ZoneC/BusY/Twice: header id 0x00000190 (CAN id 0x190) is already used by ZoneC/BusX/Twice from ZoneC to "
            "Central: two PDUs with one header id on one link. " + CLASH_HELP])
        r = {x.key: x for x in tp.plans["ZoneC"].routes if x.direction == "ETH->CAN"}
        x, y, z = r["BusX/SeatCmd"], r["BusY/SeatCmd"], r["BusZ/SeatCmd"]
        self.assertTrue(y.message.fd and not x.message.fd)
        self.assertIsNone(x.fanout_of)
        self.assertIs(y.fanout_of, x)
        self.assertIs(z.fanout_of, x)
        self.assertEqual([v.header_id for v in (x, y, z)], [0x1A4] * 3)
        self.assertEqual(y.header_note, "same as BusX/SeatCmd (1:N)")
        self.assertIn("1:N: forwarded to BusX, BusY, BusZ", x.notes)
        self.assertFalse(any("flag" in w for w in tp.warnings), tp.warnings)
        # with a header id of its own for the second Twice the file is generated: one Ethernet PDU for SeatCmd
        g.buses[1].messages = {"Twice": {"header_id": "0x1190"}}
        tp = make_topology_plan(cfg)
        self.assertEqual(tp.errors, [])
        res = dict(generate_topology(tp))
        out = Base(res["ZoneC"].output)
        ids = {p.rsplit("/", 1)[-1]: h.header_id for p, h in out.header_ids().items()}
        self.assertEqual(ids["SeatCmd_oBusX_Eth_ID"], 0x1A4)
        self.assertNotIn("SeatCmd_oBusY_Eth_ID", ids)
        maps = [out.ref(m, "SOURCE-I-PDU-REF") for m in out.root.iter("{http://autosar.org/schema/r4.0}I-PDU-MAPPING")
                if "SeatCmd" in out.refs(m, "TARGET-I-PDU-REF")[0]]
        self.assertEqual(len(maps), 3)
        self.assertEqual(len(set(maps)), 1)                             # one Ethernet PDU, three CAN buses

    def test_main_window_model(self):
        """gateway/zonal.py: what the main window does with the network, the DBC files and the routing table."""
        from ecucstudio.gateway import dbcread, nodes, routing_table, zonal
        table = [nodes.EthNode("ZoneA", "02:00:00:00:00:02", "10.0.9.2", 41200),
                 nodes.EthNode("Central", "02:00:00:00:00:01", "10.0.9.1", 41100, "hpc"),
                 nodes.EthNode("ZoneB", "", "10.0.9.3", 41300), nodes.EthNode("ZoneC", "", "10.0.9.4", 41400)]
        t = zonal.new_network(table)
        self.assertEqual((t.default_peer, [e.name for e in t.ecus]), ("Central", ["ZoneA", "ZoneB", "ZoneC"]))
        self.assertTrue(t.one_socket and t.table_hw and t.cross.also_to_default_peer)
        self.assertEqual([(r.name, r.role) for r in zonal.node_rows(t)][:2], [("Central", zonal.HPC),
                                                                              ("ZoneA", zonal.ZONAL)])
        self.assertTrue(zonal.missing(t).startswith("2. CAN buses"))
        # DBC files: node and ECU found from the node names
        dbs = {}
        for name in ("BusA", "BusB", "BusC"):
            p = os.path.join(self.tmp, name + ".dbc")
            db = dbs[os.path.abspath(p)] = dbcread.load(p)
            node = zonal.guess_node(t, db)
            zonal.add_dbc(t, p, db, node, zonal.guess_ecu(t, db, node))
        self.assertEqual([(e, b.node) for e, b in zonal.dbc_rows(t)],
                         [("ZoneA", "ZoneA"), ("ZoneA", "ZoneA"), ("ZoneB", "ZoneB")])
        self.assertEqual(zonal.guess_ecu(t, dbs[os.path.abspath(os.path.join(self.tmp, "BusA.dbc"))], "Gw_ZoneB"),
                         "ZoneB")
        self.assertTrue(zonal.missing(t).startswith("3. Routing table"))
        t.routing_table = self.cfg.routing_table
        self.assertTrue(zonal.missing(t).startswith("4. Generate"))
        t.target = "ZoneB"
        self.assertEqual(zonal.missing(t), "")
        # routing table overview before planning
        ov = zonal.overview(t, routing_table.read(t.routing_table), dbs)
        self.assertEqual((ov.rows, ov.messages, ov.signals, ov.hw, ov.problems), (6, 4, 2, 2, 1))
        self.assertEqual(ov.counts, {"CAN -> CAN inside an ECU": 1, "ECU -> ECU over Ethernet": 2,
                                     "ECU -> ECU signal (message only)": 1, "problem": 1, "LIN": 1})
        self.assertEqual([(u.network, u.ecu, u.kind) for u in ov.networks][-1], ("Lin1", "", "LIN"))
        # planning copy: ZoneC has no DBC file (Ethernet node only), only the target is generated
        t.path = os.path.join(self.tmp, "net2.json")
        p = zonal.planning_config(t, dbs)
        self.assertEqual(([e.name for e in p.ecus], [x.name for x in p.peers]), (["ZoneA", "ZoneB"],
                                                                                   ["Central", "ZoneC"]))
        self.assertEqual([(e.name, e.generate) for e in p.ecus], [("ZoneA", False), ("ZoneB", True)])
        self.assertEqual(p.ecu("ZoneB").gateway.output, os.path.join(self.tmp, "ZoneB_Gateway.arxml"))
        tplan = make_topology_plan(p, {}, {})
        self.assertEqual(tplan.errors, [])
        self.assertEqual(len(tplan.enabled_cross), 2)
        # nodes: rename keeps the DBC files, a new HPC turns the old one into a zonal ECU, removing frees the DBCs
        self.assertEqual(zonal.set_node(t, "ZoneB", zonal.NodeRow("ZoneR", zonal.ZONAL, "", "10.0.9.3", 41300)), "")
        self.assertEqual((t.target, len(t.ecu("ZoneR").gateway.buses)), ("ZoneR", 1))
        self.assertIn("letter", zonal.set_node(t, "", zonal.NodeRow("1x", zonal.ZONAL, "", "", None)))
        zonal.make_hpc(t, "ZoneC")
        self.assertEqual((t.default_peer, t.ecu("Central") is not None), ("ZoneC", True))
        zonal.remove_node(t, "ZoneA")
        self.assertEqual(len(t.unassigned), 2)
        self.assertTrue(zonal.missing(t).startswith("2. CAN buses: choose the ECU"))
        zonal.place_dbc(t, t.unassigned[0], "ZoneR")
        self.assertEqual((len(t.unassigned), len(t.ecu("ZoneR").gateway.buses)), (1, 2))
        # the network file keeps the target and the DBC files without ECU (paths relative to it)
        t.save(t.path)
        t2 = type(t).load(t.path)
        self.assertEqual((t2.target, [os.path.basename(b.dbc) for b in t2.unassigned]), ("ZoneR", ["BusB.dbc"]))
        self.assertTrue(os.path.isabs(t2.unassigned[0].dbc))
        self.assertEqual(zonal.default_nodes(t)[0].role, "hpc")


if __name__ == "__main__":
    unittest.main()
