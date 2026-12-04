import logging
import socket
import struct

from twisted.internet import reactor


LOGGER = logging.getLogger(__name__)
ASTERISK_CONTROL = ('127.0.0.1', 44967)
PEER_PORT = 50000
EXPECTED_CALLS = 4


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


class Peer:
    def __init__(self, address, callsign, inbound):
        self.callsign = callsign
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control.setblocking(False)
        self.control.bind((address, PEER_PORT + 1))
        self.active = inbound
        self.announced = False
        self.last_heartbeat = 0

    def send_sdes(self):
        self.control.sendto(rtcp_sdes(self.callsign), ASTERISK_CONTROL)

    def send_bye(self):
        self.control.sendto(rtcp_bye(), ASTERISK_CONTROL)

    def close(self):
        self.control.close()


class MultipleCalls:
    def __init__(self, module_config, test_object):
        self.test_object = test_object
        self.peers = []
        self.channels = set()
        self.hungup = set()
        self.poll_call = None
        self.verify_call = None
        self.stopping = False
        test_object.register_ami_observer(self.ami_connect)

    def ami_connect(self, ami):
        if ami.id != 0:
            return

        ami.registerEvent('Newchannel', self.new_channel)
        ami.registerEvent('Hangup', self.hangup)
        try:
            for address, callsign, inbound in (
                    ('127.0.0.2', 'IN1', True),
                    ('127.0.0.3', 'IN2', True),
                    ('127.0.0.4', 'OUT1', False),
                    ('127.0.0.5', 'OUT2', False)):
                self.peers.append(
                    Peer(address, callsign, inbound))
            for peer in self.peers[:2]:
                peer.send_sdes()
        except OSError as exc:
            self.fail('Could not initialize TLB loopback peers: %s' % exc)
            return

        for node in (5003, 5004):
            deferred = ami.originate(
                channel='Local/%d@tlb-outbound' % node,
                application='Wait',
                data='30',
                timeout=30000)
            deferred.addErrback(self.originate_failed)

        self.poll_call = reactor.callLater(0.05, self.poll_peers)

    def originate_failed(self, failure):
        self.fail('Could not originate outbound TLB call: %s' %
                  failure.getErrorMessage())
        return None

    def new_channel(self, ami, event):
        channel = event.get('channel', '')
        if channel.lower().startswith('tlb/'):
            self.channels.add(channel)
            if len(self.channels) == EXPECTED_CALLS and self.verify_call is None:
                self.verify_call = reactor.callLater(0.5, self.verify_calls)
        return ami, event

    def hangup(self, ami, event):
        channel = event.get('channel', '')
        if channel in self.channels:
            self.hungup.add(channel)
            if len(self.hungup) == EXPECTED_CALLS:
                self.finish()
        return ami, event

    def poll_peers(self):
        self.poll_call = None
        if self.stopping:
            return

        now = reactor.seconds()
        try:
            for peer in self.peers:
                while True:
                    try:
                        packet, _ = peer.control.recvfrom(2048)
                    except BlockingIOError:
                        break
                    if has_sdes(packet):
                        peer.announced = True
                        peer.active = True

                if peer.active and now - peer.last_heartbeat >= 0.25:
                    peer.send_sdes()
                    peer.last_heartbeat = now
        except OSError as exc:
            self.fail('TLB loopback peer I/O failed: %s' % exc)
            return

        self.poll_call = reactor.callLater(0.05, self.poll_peers)

    def verify_calls(self):
        self.verify_call = None
        outbound_announced = all(peer.announced for peer in self.peers[2:])
        if len(self.channels) != EXPECTED_CALLS or not outbound_announced:
            self.fail('Expected four live TLB channels and two outbound '
                      'connection requests; got %d channels, outbound '
                      'requests seen: %s' %
                      (len(self.channels), outbound_announced))
            return

        try:
            for peer in self.peers:
                peer.send_bye()
                peer.active = False
        except OSError as exc:
            self.fail('Could not disconnect TLB loopback peers: %s' % exc)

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
        if self.poll_call and self.poll_call.active():
            self.poll_call.cancel()
        if self.verify_call and self.verify_call.active():
            self.verify_call.cancel()
        for peer in self.peers:
            peer.close()
