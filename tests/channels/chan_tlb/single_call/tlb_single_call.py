import logging
import socket
import struct

from twisted.internet import reactor


LOGGER = logging.getLogger(__name__)
ASTERISK_CONTROL = ('127.0.0.1', 44967)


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


class SingleCall:
    def __init__(self, module_config, test_object):
        self.test_object = test_object
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control.setblocking(False)
        self.channel = None
        self.poll_call = None
        self.verify_call = None
        self.hangup_call = None
        self.verified = False
        self.stopping = False
        test_object.register_ami_observer(self.ami_connect)

    def ami_connect(self, ami):
        if ami.id != 0:
            return
        ami.registerEvent('Newchannel', self.new_channel)
        ami.registerEvent('NewCallerid', self.new_callerid)
        ami.registerEvent('Hangup', self.hangup)
        try:
            self.control.bind(('127.0.0.2', 50001))
            self.control.sendto(rtcp_sdes('IN1'), ASTERISK_CONTROL)
        except OSError as exc:
            self.fail('Could not initialize TLB loopback peer: %s' % exc)
            return
        self.poll_call = reactor.callLater(0.05, self.poll_peer)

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
        node = event.get('calleridnum') or event.get('CallerIDNum')
        if not node or node == '<unknown>':
            return
        if node != '5001':
            self.fail('TLB channel %s has unexpected node identity %s' %
                      (channel, node))
            return
        if self.verify_call is None:
            self.verify_call = reactor.callLater(0.5, self.verify_call_live)

    def verify_call_live(self):
        self.verify_call = None
        if self.channel is None:
            self.fail('Expected one live TLB channel')
            return
        self.verified = True
        try:
            self.control.sendto(rtcp_bye(), ASTERISK_CONTROL)
        except OSError as exc:
            self.fail('Could not disconnect TLB peer: %s' % exc)
            return
        self.hangup_call = reactor.callLater(
            5.0, self.fail,
            'TLB channel %s did not hang up after RTCP BYE' % self.channel)

    def hangup(self, ami, event):
        if event.get('channel') != self.channel:
            return ami, event
        if self.hangup_call and self.hangup_call.active():
            self.hangup_call.cancel()
        self.hangup_call = None
        if not self.verified:
            self.fail('TLB channel hung up before it was verified live')
            return ami, event
        self.finish()
        return ami, event

    def poll_peer(self):
        self.poll_call = None
        if self.stopping:
            return
        try:
            while True:
                try:
                    self.control.recvfrom(2048)
                except BlockingIOError:
                    break
        except OSError as exc:
            self.fail('TLB loopback peer I/O failed: %s' % exc)
            return
        self.poll_call = reactor.callLater(0.05, self.poll_peer)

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
        if self.hangup_call and self.hangup_call.active():
            self.hangup_call.cancel()
        self.control.close()
