"""LIN frames of a zonal ECU on Ethernet (gateway/ldfread.py, gateway/linarxml.py, gateway/lineth.py,
gateway/ethcom.py)."""
import importlib.util
import os
import re
import shutil
import tempfile
import unittest

from ecucstudio.gateway import dbcread, ldfread, linarxml, lineth

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "lin")
BODY = os.path.join(FIX, "body_lin.ldf")
REAR = os.path.join(FIX, "rear_lin.ldf")
ROOF = os.path.join(FIX, "roof_lin.arxml")          # one LIN cluster, ECU extract of its master ZoneA


class LdfTest(unittest.TestCase):
    def test_read(self):
        db = ldfread.load(BODY)
        self.assertEqual((db.name, db.master, db.slaves, db.protocol, db.speed_kbps),
                         ("BodyLIN", "ZoneA", ["Seat", "Mirror", "Sensor"], "2.1", 19.2))
        frames = {f.name: f for f in db.frames}
        self.assertEqual([(f.frame_id, f.publisher, f.length) for f in db.frames],
                         [(0x10, "ZoneA", 3), (0x21, "Mirror", 2), (0x22, "Seat", 5), (0x23, "Sensor", 1)])
        self.assertEqual(frames["Mirror_Status"].signals, [("MirrorState", 0), ("MirrorTemp", 8)])
        # periods: table length / slots; an event triggered frame carries its frames
        self.assertEqual({n: f.period_ms for n, f in frames.items()},
                         {"ZoneA_Cmd": 25.0, "Mirror_Status": 50.0, "Seat_Status": 25.0, "Sensor_Data": 50.0})
        self.assertEqual(db.event_frames, {"Status_Event": (0x30, ["Mirror_Status", "Seat_Status"])})
        self.assertEqual([f.name for f in db.diag_frames], ["MasterReq", "SlaveResp"])
        self.assertEqual(db.signals["SeatSerial"].init, 0x01020304)          # byte array: as the converter reads it
        self.assertEqual(db.signals["MirrorPos"].init, 128)
        self.assertEqual(db.signals["MirrorTemp"].encoding, "TempEnc")
        self.assertEqual(db.encodings["TempEnc"].physical, [(0, 250, 0.5, -40.0, "degC")])
        self.assertEqual(db.encodings["LampEnc"].logical, [(0, "Off"), (1, "On"), (2, "Blink")])
        rear = ldfread.load(REAR)                     # LIN 2.0, no channel name: the file name
        self.assertEqual((rear.name, [f.period_ms for f in rear.frames]), ("rear_lin", [40.0, 40.0]))


class ArxmlTest(unittest.TestCase):
    def test_read(self):
        self.assertEqual(linarxml.clusters(ROOF), [linarxml.Cluster("/Topology/Clusters/RoofLIN_Cluster", "RoofLIN",
                                                                    "ZoneA", 3)])
        db = linarxml.load(ROOF)
        self.assertEqual((db.name, db.master, db.slaves, db.protocol, db.speed_kbps, db.cluster),
                         ("RoofLIN", "ZoneA", [], "2.1", 19.2, "/Topology/Clusters/RoofLIN_Cluster"))
        # only the master's ports in an ECU extract: the publisher of a frame it receives is unknown
        self.assertEqual([(f.name, f.frame_id, f.publisher, f.length, f.period_ms) for f in db.frames],
                         [("Fr_Roof_Cmd", 0x15, "ZoneA", 2, 40.0), ("Fr_Roof_Status", 0x25, "", 5, 20.0),
                          ("Fr_Rain_Data", 0x26, "", 1, 40.0)])     # Roof_Status: also in the event triggered frame
        self.assertEqual(db.frame("Fr_Roof_Status").signals,
                         [("Sig_RoofState", 0), ("Sig_RoofTemperatureSensorValueFiltered", 8), ("Sig_RoofSerial", 24)])
        self.assertEqual(db.event_frames, {"Et_Roof_Event": (0x35, ["Fr_Roof_Status"])})
        self.assertEqual([f.name for f in db.diag_frames], ["Fr_MasterReq_RoofLIN"])      # N-PDU, id 0x3C
        serial, pos = db.signals["Sig_RoofSerial"], db.signals["Sig_RoofPos"]
        self.assertEqual((serial.size, serial.init, serial.subscribers), (16, 0x0201, ["ZoneA"]))     # byte array
        self.assertEqual((pos.init, pos.subscribers, pos.system_signal),
                         (128, [], "/Communication/SystemSignals/SysSig_RoofPos"))
        frames, notes = lineth.eth_frames(db)
        self.assertEqual([(e.frame.name, e.direction, e.note) for e in frames],
                         [("Fr_Roof_Cmd", lineth.RX, "LIN frame 0x15, ZoneA publishes it"),
                          ("Fr_Roof_Status", lineth.TX, "LIN frame 0x25, a slave publishes it")])
        self.assertEqual(notes, ["Fr_Rain_Data: between slaves (? -> nobody), ZoneA receives none of its signals: "
                                 "not on Ethernet"])
        self.assertIn("/Communication/SystemSignals/SysSig_RoofPos", linarxml.paths(ROOF))
        with self.assertRaises(ValueError):
            linarxml.load(ROOF, "OtherLIN")

    def test_input(self):
        inp = lineth.LinInput.from_dict({"ldf": ROOF, "cluster": "/Topology/Clusters/RoofLIN_Cluster", "channel": 3})
        self.assertEqual(inp.to_dict(), {"ldf": ROOF, "cluster": "/Topology/Clusters/RoofLIN_Cluster", "channel": 3})
        self.assertEqual(lineth.file_label(inp), "roof_lin.arxml : RoofLIN_Cluster")
        db = lineth.load(inp)
        self.assertEqual(lineth.bus_name(inp, db), "RoofLIN")
        self.assertEqual(lineth.load(lineth.LinInput(BODY)).name, "BodyLIN")


class EthCopyTest(unittest.TestCase):
    def test_header_id(self):
        self.assertEqual(lineth.header_id(0, 0x2B), 0x0100002B)
        self.assertEqual(lineth.header_id(2, 0x2B), 0x0102002B)
        self.assertEqual(lineth.header_id(None, 0x10), 0x01000010)

    def test_frames_and_dbc(self):
        db = ldfread.load(BODY)
        frames, notes = lineth.eth_frames(db)
        self.assertEqual([(e.frame.name, e.direction) for e in frames],
                         [("ZoneA_Cmd", lineth.RX), ("Mirror_Status", lineth.TX), ("Seat_Status", lineth.TX)])
        self.assertTrue(notes and notes[0].startswith("Sensor_Data: between slaves"), notes)
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "BodyLIN_Eth.dbc")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(lineth.dbc_text(db, "BodyLIN", "ZoneA", "Central", frames))
            d = dbcread.load(path)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(d.name, "BodyLIN_Eth")
        msgs = {m.name: m for m in d.messages}
        self.assertEqual({n: (m.can_id, m.length, m.senders) for n, m in msgs.items()},
                         {"ZoneA_Cmd": (0x10, 3, ["Central"]), "Mirror_Status": (0x21, 2, ["ZoneA"]),
                          "Seat_Status": (0x22, 5, ["ZoneA"])})
        temp = next(s for s in msgs["Mirror_Status"].signals if s.name == "MirrorTemp")
        self.assertEqual((temp.start, temp.length, temp.little_endian, temp.receivers), (8, 8, True, ["Central"]))
        serial = next(s for s in msgs["Seat_Status"].signals if s.name == "SeatSerial")
        self.assertEqual((serial.start, serial.length, serial.initial), (8, 32, 0x01020304))
        text = lineth.dbc_text(db, "BodyLIN", "ZoneA", "Central", frames)
        self.assertIn("SG_ MirrorTemp : 8|8@1+ (0.5,-40) [-40|85] \"degC\" Central", text)
        self.assertIn('BA_ "GenMsgCycleTime" BO_ 33 50;', text)
        self.assertIn('VAL_ 16 LampCmd 0 "Off" 1 "On" 2 "Blink" ;', text)


def _network(tmp):
    """The zonal test network (tests/test_gateway_zonal.py) with BodyLIN and RearLIN on ZoneA, Central the HPC."""
    try:
        from . import test_gateway_zonal as tz
    except ImportError:                 # run from the tests folder (unittest discover -s tests)
        import test_gateway_zonal as tz
    t = tz.ZonalTest("test_routes_between_ecus_come_from_the_table")
    t.setUp()
    t.cfg.default_peer = "Central"
    t.cfg.ecu("ZoneA").lin = [{"ldf": os.path.abspath(BODY)}, {"ldf": os.path.abspath(REAR), "name": "RearLIN"}]
    return t


@unittest.skipUnless(importlib.util.find_spec("cantools"), "cantools is not installed")
class NetworkTest(unittest.TestCase):
    def setUp(self):
        from ecucstudio.gateway.ethdb import vlc
        if not vlc.find():
            self.skipTest("the Vector DBC converter is not installed")
        self.t = _network(None)
        self.cfg = self.t.cfg

    def tearDown(self):
        self.t.tearDown()

    def test_save_load(self):
        from ecucstudio.gateway.topology.config import TopologyConfig
        path = os.path.join(self.t.tmp, "net.json")
        self.cfg.ecu("ZoneA").lin[1]["channel"] = 1
        self.cfg.save(path)
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn(os.path.abspath(FIX), fh.read())         # relative to the network file
        back = TopologyConfig.load(path)
        self.assertEqual([lineth.LinInput.from_dict(x) for x in back.ecu("ZoneA").lin],
                         [lineth.LinInput(os.path.abspath(BODY)), lineth.LinInput(os.path.abspath(REAR), "RearLIN", 1)])
        self.assertEqual(back.ecu("ZoneB").lin, [])

    def test_channel_numbers(self):
        """A LIN bus without channel id gets the next free one of its ECU (01, 02, 03 ...); kept in the file."""
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.config import EcuNode, TopologyConfig
        self.assertEqual(lineth.channel_numbers([0, 0, 0]), [(1, True), (2, True), (3, True)])
        self.assertEqual(lineth.channel_numbers([0, 1, 0]), [(2, True), (1, False), (3, True)])
        t = TopologyConfig()
        t.ecus += [EcuNode(name="ZoneA", lin=[{"ldf": "a.ldf"}, {"ldf": "b.ldf", "channel": 1}]),
                   EcuNode(name="ZoneB", lin=[{"ldf": "c.ldf", "channel": 2}])]
        self.assertEqual(zonal.number_lin_channels(t), ["ZoneA: a.ldf 0x02"])
        self.assertEqual([x["channel"] for x in t.ecu("ZoneA").lin], [2, 1])
        self.assertEqual(zonal.number_lin_channels(t), [])                     # once
        zonal.move_ldf(t, "ZoneA", 0, "ZoneB")                                 # 0x02 is taken there: numbered again
        self.assertEqual([x["channel"] for x in t.ecu("ZoneB").lin], [2, 1])
        zonal.move_ldf(t, "ZoneA", 0, "ZoneB")                                 # 0x01 taken too
        self.assertEqual([x["channel"] for x in t.ecu("ZoneB").lin], [2, 1, 3])

    def test_com_pdus(self):
        from ecucstudio.gateway import ethcom, zonal
        from ecucstudio.gateway.planner import APP
        from ecucstudio.gateway.topology import generate_topology, make_topology_plan
        self.cfg.target = zonal.ALL
        self.assertEqual(zonal.generate_names(self.cfg), ["ZoneA", "ZoneB"])
        tp = make_topology_plan(self.cfg)
        self.assertEqual(tp.errors, [])
        cache = {}
        lin = self.cfg.ecu("ZoneA").lin
        # 0x21 on both LIN buses with one channel id set by the user: one header id twice on ZoneA -> Central
        lin[0]["channel"] = lin[1]["channel"] = 3
        cp = ethcom.make_com_plan(self.cfg, tp, "ZoneA", cache)
        self.assertTrue(any("0x01030021 twice" in e and "channel ids" in e for e in cp.errors), cp.errors)
        # without channel ids: numbered 01, 02 in the order of the ECU's LIN buses
        for x in lin:
            x.pop("channel")
        self.assertEqual([(i.channel, i.auto_channel) for i in lineth.inputs(self.cfg, "ZoneA")], [(1, True), (2, True)])
        cp = ethcom.make_com_plan(self.cfg, tp, "ZoneA", cache)
        self.assertEqual(cp.errors, [])
        self.assertTrue(any("Sensor_Data: between slaves" in i for i in cp.infos), cp.infos)
        rows = {(r.direction, r.name): r for r in cp.rows}
        self.assertEqual({k: (hex(r.header_id), r.peers) for k, r in rows.items()},
                         {("RX", "ZoneA_Cmd"): ("0x1010010", ["Central"]), ("TX", "Mirror_Status"): ("0x1010021", ["Central"]),
                          ("TX", "Seat_Status"): ("0x1010022", ["Central"]), ("TX", "Window_Status"): ("0x1020021", ["Central"]),
                          ("RX", "Window_Cmd"): ("0x1020011", ["Central"])})
        shown = {(row[2], row[4]): row for row in ethcom.row_values(cp)}
        row = shown["Com TX (ETH)", "Mirror_Status"]
        self.assertEqual((row[0], row[3], row[5], row[14]), (APP, "BodyLIN (LIN)", "0x21",
                                                             "LIN: type 0x01, channel 0x01, frame id 0x21"))
        self.assertIn("cyclic 50 ms (schedule table Normal)", row[15])
        # the LDF import of ZoneA has the SYSTEM-SIGNALs (shared), not the Ethernet PDUs
        self.assertIn("/Signal/MirrorTemp", cp.external)
        self.assertNotIn("/PDU/Mirror_Status_oBodyLIN_Eth", cp.external)
        res = generate_topology(tp, ["ZoneA"], {"ZoneA": ethcom.gateway_writer(cp)}, {"ZoneA": cp})
        with open(res[0][1].output, encoding="utf-8") as fh:
            x = fh.read()
        for name in ("Mirror_Status_oBodyLIN_Eth", "ZoneA_Cmd_oBodyLIN_Eth", "Window_Status_oRearLIN_Eth",
                     "MirrorTemp_oMirror_Status_oBodyLIN_Eth", "SeatSerial_oSeat_Status_oBodyLIN_Eth",
                     "ZoneA_oBodyLIN_Eth_Tx", "ZoneA_oBodyLIN_Eth_Rx", "ZoneA_oRearLIN_Eth_Tx"):
            self.assertIn(f"<SHORT-NAME>{name}</SHORT-NAME>", x)
        self.assertNotIn("<SHORT-NAME>Sensor_Data", x)
        self.assertNotIn("<SYSTEM-SIGNAL>", x)                         # referenced: the LDF import's
        self.assertIn('<SYSTEM-SIGNAL-REF DEST="SYSTEM-SIGNAL">/Signal/MirrorTemp</SYSTEM-SIGNAL-REF>', x)
        self.assertEqual(sorted(int(v) for v in re.findall(r"<HEADER-ID>(\d+)</HEADER-ID>", x) if int(v) >> 24),
                         [0x01010010, 0x01010021, 0x01010022, 0x01020011, 0x01020021])
        self.assertIn("<VALUE>0.05</VALUE>", x)                         # Mirror_Status: cyclic 50 ms

    def test_converter_arxml_reads_like_the_ldf(self):
        """The Vector converter's ARXML of an LDF file (frames <frame>_o<cluster>, I-SIGNALs <signal>_o<frame>_o<cluster>)
        reads as the LDF file itself."""
        from ecucstudio.gateway.ethdb import vlc
        src = os.path.join(self.t.tmp, "body_lin.ldf")
        shutil.copy(BODY, src)
        out, notes = vlc.convert([src], vlc.find(), None, extracts=True)
        self.assertEqual([n for n in notes if n.startswith("[error]")], [])
        a, ldf = linarxml.load(out), ldfread.load(BODY)
        self.assertEqual((a.name, a.master), (ldf.name, ldf.master))
        self.assertEqual([(f.name, f.frame_id, f.length, f.period_ms, f.signals) for f in a.frames if f.publisher],
                         [(f.name, f.frame_id, f.length, f.period_ms, f.signals) for f in ldf.frames
                          if f.name != "Sensor_Data"])
        self.assertEqual(a.event_frames, ldf.event_frames)
        self.assertEqual({n: (s.size, s.init) for n, s in a.signals.items()},
                         {n: (s.size, s.init) for n, s in ldf.signals.items() if n in a.signals})
        self.assertEqual(a.signals["MirrorTemp"].system_signal, "/Signal/MirrorTemp")
        self.assertEqual([(e.frame.name, e.direction) for e in lineth.eth_frames(a)[0]],
                         [(e.frame.name, e.direction) for e in lineth.eth_frames(ldf)[0]])

    def test_arxml_com_pdus(self):
        """A LIN cluster of an ARXML file: the Ethernet I-SIGNALs reference the SYSTEM-SIGNALs of that file."""
        from ecucstudio.gateway import ethcom
        from ecucstudio.gateway.topology import generate_topology, make_topology_plan
        self.cfg.ecu("ZoneA").lin = [{"ldf": os.path.abspath(BODY)}, {"ldf": os.path.abspath(ROOF), "channel": 1}]
        tp = make_topology_plan(self.cfg)
        cp = ethcom.make_com_plan(self.cfg, tp, "ZoneA", {})
        self.assertEqual(cp.errors, [])
        self.assertTrue(any("Fr_Rain_Data: between slaves" in i for i in cp.infos), cp.infos)
        self.assertEqual({(r.direction, r.name): hex(r.header_id) for r in cp.rows if "Roof" in r.name},
                         {("RX", "Fr_Roof_Cmd"): "0x1010015", ("TX", "Fr_Roof_Status"): "0x1010025"})
        self.assertEqual(cp.system_signals["Sig_RoofPos_oFr_Roof_Cmd_oRoofLIN_Eth"],
                         "/Communication/SystemSignals/SysSig_RoofPos")
        self.assertIn("/Communication/SystemSignals/SysSig_RoofPos", cp.external)
        self.assertIn("/Signal/MirrorTemp", cp.external)                            # the LDF import
        res = generate_topology(tp, ["ZoneA"], {"ZoneA": ethcom.gateway_writer(cp)}, {"ZoneA": cp})
        with open(res[0][1].output, encoding="utf-8") as fh:
            x = fh.read()
        for name in ("Fr_Roof_Cmd_oRoofLIN_Eth", "Fr_Roof_Status_oRoofLIN_Eth", "ZoneA_oRoofLIN_Eth_Tx",
                     "Sig_RoofTemperatureSensorValueFiltered_oFr_Roof_Status_oRoofLIN_Eth"):
            self.assertIn(f"<SHORT-NAME>{name}</SHORT-NAME>", x)
        self.assertNotIn("<SYSTEM-SIGNAL>", x)
        self.assertNotIn("SysSig_RoofPos</SHORT-NAME>", x)                          # referenced, not copied
        refs = set(re.findall(r'<SYSTEM-SIGNAL-REF DEST="SYSTEM-SIGNAL">([^<]+)<', x))
        self.assertTrue({"/Communication/SystemSignals/SysSig_RoofSerial", "/Signal/MirrorTemp"} <= refs, refs)
        self.assertFalse(any(r.startswith("/Signal/Sig_") for r in refs), refs)
        self.assertEqual(sorted(int(v) for v in re.findall(r"<HEADER-ID>(\d+)</HEADER-ID>", x) if int(v) >> 16 == 0x101),
                         [0x01010015, 0x01010025])

    def test_ecu_without_can(self):
        """An ECU without CAN bus (a file with only its Com PDUs): the LDF / ARXML import has the SYSTEM-SIGNALs."""
        from ecucstudio.gateway import ethcom
        from ecucstudio.gateway.base import Base
        from ecucstudio.gateway.config import GatewayConfig
        from ecucstudio.gateway.topology import make_topology_plan
        from ecucstudio.gateway.topology.config import EcuNode
        self.cfg.ecus.append(EcuNode(name="ZoneC", ip="10.0.9.4", tx_port=41400,
                                     gateway=GatewayConfig(output=os.path.join(self.t.tmp, "ZoneC.arxml"), ecu="ZoneC"),
                                     lin=[{"ldf": os.path.abspath(BODY)}, {"ldf": os.path.abspath(ROOF), "channel": 1}]))
        cp = ethcom.make_com_plan(self.cfg, make_topology_plan(self.cfg), "ZoneC", {})
        self.assertEqual(cp.errors, [])
        res = ethcom.generate_alone(cp, os.path.join(self.t.tmp, "ZoneC_EthCom.arxml"))
        b = Base(res.output)
        self.assertEqual(b.of_type("SYSTEM-SIGNAL"), [])
        self.assertEqual(sorted(p.rsplit("/", 1)[-1] for p in b.of_type("I-SIGNAL-I-PDU")),
                         ["Fr_Roof_Cmd_oRoofLIN_Eth", "Fr_Roof_Status_oRoofLIN_Eth", "Mirror_Status_oBodyLIN_Eth",
                          "Seat_Status_oBodyLIN_Eth", "ZoneA_Cmd_oBodyLIN_Eth"])
        refs = {r for p in b.of_type("I-SIGNAL") for r in b.refs(b.el(p), "SYSTEM-SIGNAL-REF")}
        self.assertIn("/Signal/MirrorTemp", refs)
        self.assertIn("/Communication/SystemSignals/SysSig_RoofState", refs)

    def test_names_taken(self):
        """A frame named like a frame of another LIN bus of the ECU is left out (warning)."""
        from ecucstudio.gateway import ethcom
        from ecucstudio.gateway.topology import make_topology_plan
        self.cfg.ecu("ZoneA").lin.append({"ldf": os.path.abspath(REAR), "name": "SpareLIN", "channel": 2})
        self.cfg.ecu("ZoneA").lin[1]["channel"] = 1
        cp = ethcom.make_com_plan(self.cfg, make_topology_plan(self.cfg), "ZoneA", {})
        self.assertTrue(any("Window_Status is on LIN RearLIN and LIN SpareLIN" in w for w in cp.warnings), cp.warnings)
        self.assertEqual(cp.errors, [])


if __name__ == "__main__":
    unittest.main()
