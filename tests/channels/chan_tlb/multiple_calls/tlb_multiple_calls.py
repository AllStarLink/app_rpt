import logging
import socket
import struct

from twisted.internet import reactor


LOGGER = logging.getLogger(__name__)
ASTERISK_CONTROL = ('127.0.0.1', 44967)
PEER_PORT = 50000
EXPECTED_CALLS = 4
EXPECTED_NODES = ('5001', '5002', '5003', '5004')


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
    def __init__(self, address, callsign, inbound, node):
        self.callsign = callsign
        self.node = node
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control.setblocking(False)
        self.control.bind((address, PEER_PORT + 1))
        self.active = inbound
        self.disconnected = False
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
        self.peer_by_node = {}
        self.channels = set()
        self.live_channels = set()
        self.hungup = set()
        self.node_channels = {}
        self.channel_nodes = {}
        self.outbound_responses = set()
        self.pending_originate_responses = {}
        self.poll_call = None
        self.verify_call = None
        self.disconnect_call = None
        self.disconnect_index = 0
        self.pending_node = None
        self.verified = False
        self.stopping = False
        test_object.register_ami_observer(self.ami_connect)

    def ami_connect(self, ami):
        if ami.id != 0:
            return

        ami.registerEvent('Newchannel', self.new_channel)
        ami.registerEvent('NewCallerid', self.new_callerid)
        ami.registerEvent('Hangup', self.hangup)
        ami.registerEvent('OriginateResponse', self.originate_response)
        try:
            for address, callsign, inbound, node in (
                    ('127.0.0.2', 'IN1', True, '5001'),
                    ('127.0.0.3', 'IN2', True, '5002'),
                    ('127.0.0.4', 'OUT1', False, '5003'),
                    ('127.0.0.5', 'OUT2', False, '5004')):
                peer = Peer(address, callsign, inbound, node)
                self.peers.append(peer)
                self.peer_by_node[node] = peer
            for peer in self.peers[:2]:
                peer.send_sdes()
        except OSError as exc:
            self.fail('Could not initialize TLB loopback peers: %s' % exc)
            return

        for node in (5003, 5004):
            deferred = ami.originate(
                channel='TLB/%d/%d/1000' % (node, node),
                application='Wait',
                data='30',
                timeout=30,
                nowait=True)
            deferred.addErrback(self.originate_failed)

        self.poll_call = reactor.callLater(0.05, self.poll_peers)

    def originate_response(self, ami, event):
        channel = event.get('channel') or event.get('Channel', '')
        if not channel:
            return ami, event

        node = self.channel_nodes.get(channel)
        if node is None:
            self.pending_originate_responses.setdefault(channel, []).append(event)
            return ami, event

        self._handle_originate_response(node, event)
        return ami, event

    def _handle_originate_response(self, node, event):
        if node not in ('5003', '5004'):
            return

        response = event.get('response') or event.get('Response', '')
        if response.lower() != 'success':
            self.fail('Outbound call to TLB node %s failed: %s (reason %s)' %
                      (node, response or 'unknown response',
                       event.get('reason') or event.get('Reason', 'unknown')))
            return

        self.outbound_responses.add(node)
        self.maybe_schedule_verification()

    def originate_failed(self, failure):
        self.fail('Could not originate outbound TLB call: %s' %
                  failure.getErrorMessage())
        return None

    def new_channel(self, ami, event):
        channel = event.get('channel', '')
        if channel.lower().startswith('tlb/'):
            self.channels.add(channel)
            self.live_channels.add(channel)
            node = event.get('calleridnum') or event.get('CallerIDNum')
            if node and node != '<unknown>' and not self.map_channel_node(channel, node):
                return ami, event
            self.maybe_schedule_verification()
        return ami, event

    def new_callerid(self, ami, event):
        channel = event.get('channel', '')
        if channel not in self.channels:
            return ami, event

        node = event.get('calleridnum') or event.get('CallerIDNum')
        if not node or node == '<unknown>':
            return ami, event
        if not self.map_channel_node(channel, node):
            return ami, event
        self.maybe_schedule_verification()
        return ami, event

    def map_channel_node(self, channel, node):
        if node not in self.peer_by_node:
            self.fail('TLB channel %s has unexpected node identity %s' %
                      (channel, node))
            return False

        mapped_node = self.channel_nodes.get(channel)
        mapped_channel = self.node_channels.get(node)
        if mapped_node == node and mapped_channel == channel:
            return True
        if mapped_node is not None or mapped_channel is not None:
            self.fail('TLB channel %s has duplicate node identity %s' %
                      (channel, node))
            return False

        self.channel_nodes[channel] = node
        self.node_channels[node] = channel
        for pending_event in self.pending_originate_responses.pop(channel, []):
            self._handle_originate_response(node, pending_event)
        return True

    def maybe_schedule_verification(self):
        if (len(self.channels) == EXPECTED_CALLS and
                len(self.node_channels) == EXPECTED_CALLS and
                self.outbound_responses == {'5003', '5004'} and
                self.verify_call is None):
            self.verify_call = reactor.callLater(0.5, self.verify_calls)

    def hangup(self, ami, event):
        channel = event.get('channel', '')
        if channel in self.channels:
            if not self.verified:
                self.fail('TLB channel %s hung up before all calls were '
                          'verified live' % channel)
                return ami, event
            if self.pending_node is None or \
                    self.node_channels.get(self.pending_node) != channel:
                self.fail('Unexpected TLB channel %s hung up while waiting '
                          'for node %s on channel %s' %
                          (channel, self.pending_node,
                           self.node_channels.get(self.pending_node)))
                return ami, event
            self.live_channels.discard(channel)
            self.hungup.add(channel)
            self.pending_node = None
            self.disconnect_index += 1
            if self.disconnect_index == EXPECTED_CALLS:
                if len(self.hungup) == EXPECTED_CALLS and not self.live_channels:
                    self.finish()
                else:
                    self.fail('TLB calls did not all disconnect cleanly')
            else:
                self.disconnect_call = reactor.callLater(
                    0.5, self.disconnect_next)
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
                    if has_sdes(packet) and not peer.disconnected:
                        peer.announced = True
                        peer.active = True

                if (peer.active and not peer.disconnected and
                        now - peer.last_heartbeat >= 0.25):
                    peer.send_sdes()
                    peer.last_heartbeat = now
        except OSError as exc:
            self.fail('TLB loopback peer I/O failed: %s' % exc)
            return

        self.poll_call = reactor.callLater(0.05, self.poll_peers)

    def verify_calls(self):
        self.verify_call = None
        outbound_announced = all(peer.announced for peer in self.peers[2:])
        if (len(self.channels) != EXPECTED_CALLS or
                len(self.live_channels) != EXPECTED_CALLS or
                set(self.node_channels) != set(EXPECTED_NODES) or
                not outbound_announced):
            self.fail('Expected four live TLB channels and two outbound '
                      'connection requests; got %d total channels, %d live '
                      'channels, outbound requests seen: %s' %
                      (len(self.channels), len(self.live_channels),
                       outbound_announced))
            return

        self.verified = True
        self.disconnect_next()

    def disconnect_next(self):
        self.disconnect_call = None
        if self.stopping:
            return

        remaining_nodes = EXPECTED_NODES[self.disconnect_index:]
        expected_live = {
            self.node_channels[node]
            for node in remaining_nodes
            if node in self.node_channels
        }
        if self.live_channels != expected_live:
            self.fail('Unexpected live TLB channels before next disconnect: '
                      '%s' % sorted(self.live_channels))
            return

        if self.disconnect_index >= EXPECTED_CALLS:
            self.fail('All TLB peers were disconnected without completing '
                      'the test')
            return

        node = EXPECTED_NODES[self.disconnect_index]
        peer = self.peer_by_node[node]
        self.pending_node = node
        peer.disconnected = True
        peer.active = False
        try:
            peer.send_bye()
        except OSError as exc:
            self.fail('Could not disconnect TLB peer %s: %s' % (node, exc))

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
        if self.disconnect_call and self.disconnect_call.active():
            self.disconnect_call.cancel()
        for peer in self.peers:
            peer.close()
