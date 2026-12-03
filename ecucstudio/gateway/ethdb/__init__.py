"""ETH database: the CAN messages of several DBC nodes, merged into one Ethernet ECU, as Com PDUs on Ethernet.

Inputs: DBC files of the vehicle network, the Ethernet ECUs (IP, MAC, port) and which DBC node belongs to which
Ethernet ECU. Output per ECU: a system description (ARXML) for its DaVinci project. Every message the ECU sends or
receives through another Ethernet ECU becomes an I-SIGNAL-I-PDU on a SoAd socket connection (header id = CAN id),
with I-SIGNAL-PORTs so that DaVinci makes ComIPdus and ComSignals. Signals, PDUs and data types are taken from the
Vector DBC converter (the one DaVinci uses to import a DBC file), so that the SWC side sees the same system signals,
compu methods and Com signal names as with the DBC import.
"""
from .config import EthDbConfig, EthDbNode
from .planner import EthDbPlan, MessagePlan, make_plan
from .writer import generate

__all__ = ["EthDbConfig", "EthDbNode", "EthDbPlan", "MessagePlan", "make_plan", "generate"]
