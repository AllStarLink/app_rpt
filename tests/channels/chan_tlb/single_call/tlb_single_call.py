import os
import sys

from twisted.internet import reactor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tlb_common import (POLL_INTERVAL, TlbPeer, TlbTest,  # noqa: E402
                        callerid_node)


class SingleCall(TlbTest):
    def __init__(self, module_config, test_object):
        self.peer = TlbPeer('127.0.0.2', 'IN1', '5001')
        super(SingleCall, self).__init__(test_object, [self.peer])
        self.channel = None
        self.verified = False

    def register_events(self, ami):
        ami.registerEvent('Newchannel', self.new_channel)
        ami.registerEvent('NewCallerid', self.new_callerid)
        ami.registerEvent('Hangup', self.hangup)

    def start(self, ami):
        try:
            self.peer.send_sdes()
        except OSError as exc:
            self.fail('Could not initialize TLB loopback peer: %s' % exc)
            return
        self.schedule('poll', POLL_INTERVAL, self.poll_peers)

    def new_channel(self, ami, event):
        channel = event.get('channel', '')
        if not channel.lower().startswith('tlb/'):
            return ami, event
        self.channel = channel
        self.check_node_identity(event)
        return ami, event

    def new_callerid(self, ami, event):
        if event.get('channel') == self.channel:
            self.check_node_identity(event)
        return ami, event

    def check_node_identity(self, event):
        channel = event.get('channel', '')
        node = callerid_node(event)
        if not node or node == '<unknown>':
            return
        if node != '5001':
            self.fail('TLB channel %s has unexpected node identity %s' %
                      (channel, node))
            return
        if self.timers.get('verify') is None:
            self.schedule('verify', 0.5, self.verify_call_live)

    def verify_call_live(self):
        self.timers['verify'] = None
        if self.channel is None:
            self.fail('Expected one live TLB channel')
            return
        self.verified = True
        try:
            self.peer.send_bye()
        except OSError as exc:
            self.fail('Could not disconnect TLB peer: %s' % exc)
            return
        self.schedule('hangup', 5.0, self.fail,
                      'TLB channel %s did not hang up after RTCP BYE' %
                      self.channel)

    def hangup(self, ami, event):
        if event.get('channel') != self.channel:
            return ami, event
        self.cancel('hangup')
        if not self.verified:
            self.fail('TLB channel hung up before it was verified live')
            return ami, event
        self.finish()
        return ami, event
