"""Header ids of the PDUs on Ethernet (gateway/header_id.py): format, Com TX channel, receiver's pick, invariant."""
import unittest

from ecucstudio.gateway import header_id as h


class FormatTest(unittest.TestCase):
    def test_encode_decode(self):
        """TT CC IIII: type, channel, id cut to 1, 1 and 2 bytes."""
        self.assertEqual(h.encode(h.TYPE_CAN, 0x0B, 0x112), 0x000B0112)
        self.assertEqual(h.decode(0x000B0112), (h.TYPE_CAN, 0x0B, 0x112))
        self.assertEqual(h.encode(h.TYPE_LIN, 2, 0x21), 0x01020021)
        self.assertEqual(h.lin_header_id(None, 0x21), 0x01000021)
        self.assertEqual(h.encode(0x1FF, 0x1FF, 0x1FFFF), 0xFFFFFFFF)

    def test_can_header_id(self):
        self.assertEqual(h.channel_header_id(5, 0x49A), 0x0005049A)
        self.assertIsNone(h.channel_header_id(None, 0x49A))
        self.assertIsNone(h.channel_header_id(3, 0x18FF0001))          # CAN id longer than 2 bytes: the CAN id
        self.assertEqual(h.bus_channel("0x0C"), 12)
        self.assertIsNone(h.bus_channel(256))


class ComTxChannelTest(unittest.TestCase):
    def test_rule_v3_row(self):
        """One channel for every receiver: the "channel" of the row."""
        row = {"message": "M", "direction": "TX", "channel": 1, "peers": ["ZoneB", "HPC"]}
        self.assertEqual(h.com_tx_channel(row, {"HPC"}), (1, {}))
        self.assertEqual(h.com_tx_channel({"peers": ["ZoneB"]}), (None, {}))

    def test_rule_v2_row(self):
        """"peer_channels" of rule v2: the HPC's channel (the bus of the message in the old network) for everyone;
        the receivers whose channel changes are returned."""
        row = {"channel": 12, "peer_channels": {"HPC": 1}, "peers": ["ZoneB", "ZoneC", "HPC"]}
        self.assertEqual(h.com_tx_channel(row, {"HPC"}), (1, {"ZoneB": 12, "ZoneC": 12}))

    def test_several_peer_channels(self):
        """Edited by hand with two values: the one of the node outside the network file."""
        row = {"channel": 4, "peer_channels": {"ZoneB": 9, "HPC": 3}, "peers": ["ZoneB", "HPC"]}
        self.assertEqual(h.com_tx_channel(row, {"HPC"}), (3, {"ZoneB": 9}))
        self.assertEqual(h.com_tx_channel(row, set()), (3, {"ZoneB": 9}))     # else the first receiver by name


class PickTest(unittest.TestCase):
    def test_message_first(self):
        """The PDU of the receiver's message, even when another PDU has the receiver's channel (rule v2 took it)."""
        cands = [(9, "Door2"), (3, "Door")]
        self.assertEqual(h.pick(cands, 9, "Door"), (1, False))

    def test_channel_between_copies(self):
        """The same message from two buses (a backup bus): the one with the receiver's channel."""
        cands = [(2, "Brake"), (7, "Brake")]
        self.assertEqual(h.pick(cands, 7, "Brake"), (1, False))
        self.assertEqual(h.pick(cands, 5, "Brake"), (0, True))       # neither: the first, ambiguous

    def test_other_name(self):
        """No PDU of that name: the one with the channel, else the only one."""
        self.assertEqual(h.pick([(4, "A"), (1, "B")], 1, "Renamed"), (1, False))
        self.assertEqual(h.pick([(4, "A")], 1, "Renamed"), (0, False))
        self.assertEqual(h.pick([(4, "A"), (1, "B")], 3, "Renamed"), (0, True))
        self.assertEqual(h.pick([], 3, "A"), (None, False))


class InvariantTest(unittest.TestCase):
    def test_low_bytes_are_the_can_id(self):
        ok = [("channel form", 0x000B0112, 0x112, False), ("CAN id", 0x112, 0x112, False),
              ("flag", 0x20000112, 0x112, False), ("extended", 0x98FF0001, 0x18FF0001, False),
              ("set by the user", 0x12345678, 0x112, True)]
        self.assertEqual(h.id_problems(ok), [])
        self.assertEqual(h.id_problems([("Zone/Bus/M", 0x00010211, 0x212, False)]),
                         ["Zone/Bus/M 0x00010211 (CAN id 0x212)"])


if __name__ == "__main__":
    unittest.main()
