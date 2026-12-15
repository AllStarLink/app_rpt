"""Shared helpers for the chan_tlb tests."""

import logging
import socket
import struct

from twisted.internet import reactor


LOGGER = logging.getLogger(__name__)
ASTERISK_CONTROL = ('127.0.0.1', 44967)
PEER_PORT = 50000
POLL_INTERVAL = 0.05
HEARTBEAT_INTERVAL = 0.25


def rtcp_sdes(callsign):
    callsign = callsign.encode('ascii')
    chunk = b'\x00\x00\x00\x00\x02' + bytes([len(callsign)]) + callsign + b'\x00'
    packet = bytearray(b'\x81\xca\x00\x00' + chunk)
    packet.extend(b'\x00' * (-len(packet) % 4))
    struct.pack_into('!H', packet, 2, len(packet) // 4 - 1)
    return b'\x80\xc9\x00\x01\x00\x00\x00\x00' + bytes(packet)


def rtcp_bye():
    return b'\x80\xc9\x00\x01\x00\x00\x00\x00' + \
        b'\x81\xcb\x00\x02\x00\x00\x00\x00\x03bye'


def has_sdes(packet):
    offset = 0
    while offset + 4 <= len(packet):
        packet_type = packet[offset + 1]
        packet_size = (struct.unpack_from('!H', packet, offset + 2)[0] + 1) * 4
        if packet_size < 4 or offset + packet_size > len(packet):
            return False
        if packet_type == 202:
            return True
        offset += packet_size
    return False


def callerid_node(event):
    return event.get('calleridnum') or event.get('CallerIDNum')


class TlbPeer:
    """A loopback RTCP peer that talks to the Asterisk TLB control socket."""

    def __init__(self, address, callsign, node, inbound=True):
        self.callsign = callsign
        self.node = node
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control.setblocking(False)
        self.control.bind((address, PEER_PORT + 1))
        self.active = inbound
        self.disconnected = False
        self.announced = False
        self.saw_sdes = False
        self.last_sdes = 0.0
        self.last_heartbeat = 0

    def send_sdes(self):
        self.control.sendto(rtcp_sdes(self.callsign), ASTERISK_CONTROL)

    def send_bye(self):
        self.control.sendto(rtcp_bye(), ASTERISK_CONTROL)

    def receive(self, size=2048):
        """Return every waiting packet and do not block."""
        packets = []
        while True:
            try:
                packets.append(self.control.recvfrom(size)[0])
            except BlockingIOError:
                return packets

    def close(self):
        self.control.close()


class TlbTest:
    """Base class for the chan_tlb tests.

    It holds the test object, the peers, the pending reactor timers, and the
    shared AMI start, poll, pass/fail and cleanup behaviour.
    """

    def __init__(self, test_object, peers):
        self.test_object = test_object
        self.peers = list(peers)
        self.timers = {}
        self.stopping = False
        test_object.register_ami_observer(self.ami_connect)

    def ami_connect(self, ami):
        if ami.id != 0:
            return
        self.register_events(ami)
        self.start(ami)

    def register_events(self, ami):
        """Register the AMI events that the test needs."""

    def start(self, ami):
        """Start the test after the first AMI connection."""

    def poll_tick(self, now):
        for peer in self.peers:
            peer.receive()

    def poll_peers(self):
        self.timers['poll'] = None
        if self.stopping:
            return
        try:
            self.poll_tick(reactor.seconds())
        except OSError as exc:
            self.fail('TLB loopback peer I/O failed: %s' % exc)
            return
        self.schedule('poll', POLL_INTERVAL, self.poll_peers)

    def schedule(self, name, delay, func, *args):
        self.cancel(name)
        self.timers[name] = reactor.callLater(delay, func, *args)
        return self.timers[name]

    def cancel(self, name):
        call = self.timers.get(name)
        if call and call.active():
            call.cancel()
        self.timers[name] = None

    def finish(self):
        if self.stopping:
            return
        self.stopping = True
        self.test_object.set_passed(True)
        self.cleanup()
        self.test_object.stop_reactor()

    def fail(self, message):
        if self.stopping:
            return
        LOGGER.error(message)
        self.stopping = True
        self.test_object.set_passed(False)
        self.cleanup()
        self.test_object.stop_reactor()

    def cleanup(self):
        for name in self.timers:
            self.cancel(name)
        for peer in self.peers:
            peer.close()
