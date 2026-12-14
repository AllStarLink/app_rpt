import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tlb_common import (HEARTBEAT_INTERVAL, POLL_INTERVAL,  # noqa: E402
                        TlbPeer, TlbTest, callerid_node, has_sdes)


EXPECTED_CALLS = 4
EXPECTED_NODES = ('5001', '5002', '5003', '5004')


class MultipleCalls(TlbTest):
    def __init__(self, module_config, test_object):
        peers = [
            TlbPeer(address, callsign, node, inbound)
            for address, callsign, inbound, node in (
                ('127.0.0.2', 'IN1', True, '5001'),
                ('127.0.0.3', 'IN2', True, '5002'),
                ('127.0.0.4', 'OUT1', False, '5003'),
                ('127.0.0.5', 'OUT2', False, '5004'))
        ]
        super(MultipleCalls, self).__init__(test_object, peers)
        self.peer_by_node = {peer.node: peer for peer in peers}
        self.channels = set()
        self.live_channels = set()
        self.hungup = set()
        self.node_channels = {}
        self.channel_nodes = {}
        self.outbound_responses = set()
        self.pending_originate_responses = {}
        self.disconnect_index = 0
        self.pending_node = None
        self.verified = False

    def register_events(self, ami):
        ami.registerEvent('Newchannel', self.new_channel)
        ami.registerEvent('NewCallerid', self.new_callerid)
        ami.registerEvent('Hangup', self.hangup)
        ami.registerEvent('OriginateResponse', self.originate_response)

    def start(self, ami):
        try:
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

        self.schedule('poll', POLL_INTERVAL, self.poll_peers)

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
            node = callerid_node(event)
            if node and node != '<unknown>' and not self.map_channel_node(channel, node):
                return ami, event
            self.maybe_schedule_verification()
        return ami, event

    def new_callerid(self, ami, event):
        channel = event.get('channel', '')
        if channel not in self.channels:
            return ami, event

        node = callerid_node(event)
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
                self.timers.get('verify') is None):
            self.schedule('verify', 0.5, self.verify_calls)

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
                self.schedule('disconnect', 0.5, self.disconnect_next)
        return ami, event

    def poll_tick(self, now):
        for peer in self.peers:
            for packet in peer.receive():
                if has_sdes(packet) and not peer.disconnected:
                    peer.announced = True
                    peer.active = True

            if (peer.active and not peer.disconnected and
                    now - peer.last_heartbeat >= HEARTBEAT_INTERVAL):
                peer.send_sdes()
                peer.last_heartbeat = now

    def verify_calls(self):
        self.timers['verify'] = None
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
        self.timers['disconnect'] = None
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
