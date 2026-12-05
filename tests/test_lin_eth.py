"""LIN frames of a zonal ECU on Ethernet (gateway/ldfread.py, gateway/lineth.py, gateway/ethcom.py)."""
import importlib.util
import os
import re
import shutil
import tempfile
import unittest

from ecucstudio.gateway import dbcread, ldfread, lineth

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "lin")
BODY = os.path.join(FIX, "body_lin.ldf")
REAR = os.path.join(FIX, "rear_lin.ldf")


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
        self.assertEqual(db.signals["SeatSerial"].init, 0x04030201)          # byte array: first byte lowest
        self.assertEqual(db.signals["MirrorPos"].init, 128)
        self.assertEqual(db.signals["MirrorTemp"].encoding, "TempEnc")
        self.assertEqual(db.encodings["TempEnc"].physical, [(0, 250, 0.5, -40.0, "degC")])
        self.assertEqual(db.encodings["LampEnc"].logical, [(0, "Off"), (1, "On"), (2, "Blink")])
        rear = ldfread.load(REAR)                     # LIN 2.0, no channel name: the file name
        self.assertEqual((rear.name, [f.period_ms for f in rear.frames]), ("rear_lin", [40.0, 40.0]))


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
        self.assertEqual((serial.start, serial.length, serial.initial), (8, 32, 0x04030201))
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

    def test_com_pdus(self):
        from ecucstudio.gateway import ethcom, zonal
        from ecucstudio.gateway.planner import APP
        from ecucstudio.gateway.topology import generate_topology, make_topology_plan
        self.cfg.target = zonal.ALL
        self.assertEqual(zonal.generate_names(self.cfg), ["ZoneA", "ZoneB"])
        tp = make_topology_plan(self.cfg)
        self.assertEqual(tp.errors, [])
        cache = {}
        cp = ethcom.make_com_plan(self.cfg, tp, "ZoneA", cache)
        # 0x21 on both LIN buses, both channel 0: one header id twice on ZoneA -> Central
        self.assertTrue(any("0x01000021 twice" in e and "channel ids" in e for e in cp.errors), cp.errors)
        self.cfg.ecu("ZoneA").lin[1]["channel"] = 1
        cp = ethcom.make_com_plan(self.cfg, tp, "ZoneA", cache)
        self.assertEqual(cp.errors, [])
        self.assertTrue(any("Sensor_Data: between slaves" in i for i in cp.infos), cp.infos)
        rows = {(r.direction, r.name): r for r in cp.rows}
        self.assertEqual({k: (hex(r.header_id), r.peers) for k, r in rows.items()},
                         {("RX", "ZoneA_Cmd"): ("0x1000010", ["Central"]), ("TX", "Mirror_Status"): ("0x1000021", ["Central"]),
                          ("TX", "Seat_Status"): ("0x1000022", ["Central"]), ("TX", "Window_Status"): ("0x1010021", ["Central"]),
                          ("RX", "Window_Cmd"): ("0x1010011", ["Central"])})
        shown = {(row[2], row[4]): row for row in ethcom.row_values(cp)}
        row = shown["Com TX (ETH)", "Mirror_Status"]
        self.assertEqual((row[0], row[3], row[5], row[14]), (APP, "BodyLIN (LIN)", "0x21",
                                                             "LIN: type 0x01, channel 0x00, frame id 0x21"))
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
                         [0x01000010, 0x01000021, 0x01000022, 0x01010011, 0x01010021])
        self.assertIn("<VALUE>0.05</VALUE>", x)                         # Mirror_Status: cyclic 50 ms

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
