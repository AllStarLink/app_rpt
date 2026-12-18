"""Event-driven test for the chan_simpleusb USB device lifecycle.

An LD_PRELOAD shim mocks the USB radio device. The test starts a SimpleUSB
channel with the device disconnected, connects it, disconnects it, then
reconnects it. Every check is triggered by an AMI event or command response.
"""

import logging
import os
import subprocess
import tempfile

from twisted.internet import defer, reactor
from twisted.python.failure import Failure

from asterisk.test_case import TestCaseModule


LOGGER = logging.getLogger(__name__)

MODULE = 'chan_simpleusb.so'
CHANNEL = 'SimpleUSB/usb'
DEVICE_ASSIGNED = 'Device [usb] is assigned to device=1-1.2:1.0 card=0'
DEVICE_UNASSIGNED = 'Device [usb] is assigned to device=unassigned card=-1'
TUNE_ASSIGNED = 'Current setting on Rx Channel is 450'
TUNE_UNASSIGNED = ('Device usb is selected, the associated USB device string '
                   '1-1.2:1.0 was not found')
FAULT_WAIT = 'Channel usb: No matching USB radio device is currently available'
RECOVERY = 'Channel usb: USB radio device recovered (1-1.2:1.0)'
POLL_INTERVAL = 0.05
POLL_TIMEOUT = 10


class SimpleUsbUsbMockTest(TestCaseModule):
    """Drive the mocked USB device from disconnected to connected and back."""

    def __init__(self, test_path='', test_config=None):
        self._temporary_directory = tempfile.TemporaryDirectory()
        self._state_path = os.path.join(
            self._temporary_directory.name, 'usb_state')
        self._write_state(False)

        shim_c = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), '..', 'usb_mock_shim.c')
        shim_so = os.path.join(
            self._temporary_directory.name, 'usb_mock_shim.so')
        subprocess.run(
            ['gcc', '-shared', '-fPIC', shim_c, '-o', shim_so],
            check=True,
        )

        self._orig_ld_preload = os.environ.get('LD_PRELOAD')
        self._orig_mock_state = os.environ.get('SIMPLEUSB_MOCK_STATE')
        os.environ['LD_PRELOAD'] = (
            '%s:%s' % (shim_so, self._orig_ld_preload)
            if self._orig_ld_preload else shim_so
        )
        os.environ['SIMPLEUSB_MOCK_STATE'] = self._state_path

        try:
            super().__init__(test_path, test_config)
        except Exception:
            self._cleanup(None)
            raise
        self.register_stop_observer(self._cleanup)

    def _write_state(self, present):
        temp_path = self._state_path + '.tmp'
        with open(temp_path, 'w') as state_file:
            state_file.write('1' if present else '0')
        os.replace(temp_path, self._state_path)

    def _cleanup(self, result):
        if self._orig_ld_preload is None:
            os.environ.pop('LD_PRELOAD', None)
        else:
            os.environ['LD_PRELOAD'] = self._orig_ld_preload
        if self._orig_mock_state is None:
            os.environ.pop('SIMPLEUSB_MOCK_STATE', None)
        else:
            os.environ['SIMPLEUSB_MOCK_STATE'] = self._orig_mock_state
        self._temporary_directory.cleanup()
        return result

    def ami_connect(self, ami):
        deferred = self.run_test(ami)
        deferred.addErrback(self.on_failure)

    def on_failure(self, failure):
        LOGGER.error('chan_simpleusb usb mock test failed: %s',
                     failure.getErrorMessage())
        LOGGER.error(failure.getTraceback())
        self.set_passed(False)
        self.stop_reactor()

    def on_reactor_timeout(self):
        self.set_passed(False)

    def cli(self, ami, command):
        """Run one CLI command over AMI, triggered by its response."""
        def check_response(response):
            if response.get('response') != 'Success':
                raise AssertionError(
                    'AMI command %r failed: %r' % (command, response))
            return response.get('output', '')

        deferred = ami.sendDeferred({
            'action': 'Command',
            'command': command,
        })
        deferred.addCallback(check_response)
        return deferred

    def expect_in(self, text, expected, context):
        if expected not in text:
            raise AssertionError(
                '%s: expected %r in output %r' % (context, expected, text))

    def poll_cli(self, ami, command, expected, context):
        """Repeat a CLI command until its output contains expected text."""
        deferred = defer.Deferred()
        deadline = reactor.seconds() + POLL_TIMEOUT

        def on_output(output):
            if expected in output:
                if not deferred.called:
                    deferred.callback(output)
                return
            if reactor.seconds() >= deadline:
                if not deferred.called:
                    deferred.errback(Failure(AssertionError(
                        '%s: expected %r in output %r'
                        % (context, expected, output))))
                return
            reactor.callLater(POLL_INTERVAL, attempt)

        def attempt():
            if self._stopping or deferred.called:
                return
            self.cli(ami, command).addCallbacks(
                on_output,
                lambda failure: deferred.called or deferred.errback(failure))

        attempt()
        return deferred

    def log_count(self, messages_path, text):
        """Return the current number of matches for text in the messages log."""
        try:
            with open(messages_path, 'r', errors='ignore') as log_file:
                return log_file.read().count(text)
        except OSError:
            return 0

    def poll_log(self, messages_path, text, count, context):
        """Wait until the Asterisk messages log contains text count times."""
        deferred = defer.Deferred()
        deadline = reactor.seconds() + POLL_TIMEOUT

        def attempt():
            if self._stopping or deferred.called:
                return
            try:
                with open(messages_path, 'r', errors='ignore') as log_file:
                    content = log_file.read()
            except OSError as exc:
                if not deferred.called:
                    deferred.errback(Failure(AssertionError(
                        '%s: cannot read log: %s' % (context, exc))))
                return
            matches = content.count(text)
            if matches >= count:
                if not deferred.called:
                    deferred.callback(matches)
                return
            if reactor.seconds() >= deadline:
                if not deferred.called:
                    deferred.errback(Failure(AssertionError(
                        '%s: expected %d log matches for %r, got %d'
                        % (context, count, text, matches))))
                return
            reactor.callLater(POLL_INTERVAL, attempt)

        attempt()
        return deferred

    def wait_for_event(self, ami, event_name, predicate):
        deferred = defer.Deferred()

        def handler(ami_obj, event):
            if predicate(event):
                ami_obj.deregisterEvent(event_name, handler)
                if not deferred.called:
                    deferred.callback(event)
            return ami_obj, event

        ami.registerEvent(event_name, handler)
        return deferred

    @defer.inlineCallbacks
    def run_test(self, ami):
        messages_path = self.ast[0].get_path('astlogdir', 'messages.txt')
        fault_count = self.log_count(messages_path, FAULT_WAIT)
        channel_deferred = self.wait_for_event(
            ami, 'Newchannel',
            lambda event: event.get('channel') == CHANNEL)
        originate_deferred = ami.sendDeferred({
            'action': 'Originate',
            'channel': CHANNEL,
            'application': 'Wait',
            'data': '60',
            'async': 'true',
        })
        response = yield originate_deferred
        if response.get('response') != 'Success':
            raise AssertionError('Originate failed: %r' % (response,))
        channel_event = yield channel_deferred
        channel = channel_event['channel']

        # Start with the device disconnected and wait for the first fault.
        yield self.poll_log(messages_path, FAULT_WAIT, fault_count + 1,
                            'initial fault')
        output = yield self.cli(ami, 'susb active show')
        self.expect_in(output, DEVICE_UNASSIGNED, 'initial active show')
        output = yield self.cli(ami, 'susb tune rx')
        self.expect_in(output, TUNE_UNASSIGNED, 'initial tune rx')

        # Connect the mocked USB device and wait for acquisition and audio.
        recovery_count = self.log_count(messages_path, RECOVERY)
        self._write_state(True)
        yield self.poll_log(messages_path, RECOVERY, recovery_count + 1,
                            'connect recovery')
        yield self.poll_cli(ami, 'susb active show', DEVICE_ASSIGNED,
                            'connect active show')
        yield self.poll_cli(ami, 'susb tune rx', TUNE_ASSIGNED,
                            'connect tune rx')

        # Disconnect the device and wait for the audio fault and lease release.
        fault_count = self.log_count(messages_path, FAULT_WAIT)
        self._write_state(False)
        yield self.poll_log(messages_path, FAULT_WAIT, fault_count + 1,
                            'disconnect fault')
        yield self.poll_cli(ami, 'susb tune rx', TUNE_UNASSIGNED,
                            'disconnect tune rx')
        yield self.poll_cli(ami, 'susb active show', DEVICE_UNASSIGNED,
                            'disconnect active show')

        # Reconnect the device and wait for recovery and audio again.
        recovery_count = self.log_count(messages_path, RECOVERY)
        self._write_state(True)
        yield self.poll_log(messages_path, RECOVERY, recovery_count + 1,
                            'reconnect recovery')
        yield self.poll_cli(ami, 'susb active show', DEVICE_ASSIGNED,
                            'reconnect active show')
        yield self.poll_cli(ami, 'susb tune rx', TUNE_ASSIGNED,
                            'reconnect tune rx')

        # Hang up the active SimpleUSB channel, triggered by its Hangup event.
        hangup_deferred = self.wait_for_event(
            ami, 'Hangup', lambda event: event.get('channel') == channel)
        response = yield ami.sendDeferred({
            'action': 'Hangup',
            'channel': channel,
        })
        if response.get('response') != 'Success':
            raise AssertionError('Hangup failed: %r' % (response,))
        yield hangup_deferred

        self.set_passed(True)
        self.stop_reactor()
