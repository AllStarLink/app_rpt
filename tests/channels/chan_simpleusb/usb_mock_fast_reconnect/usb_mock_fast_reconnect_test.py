"""Event-driven test for a fast USB disconnect and reconnect.

The shared LD_PRELOAD shim mocks the USB radio device in held-read mode. When
the device goes absent, the audio thread's read blocks. The test connects the
device again before the HID thread sees the audio stall. The HID thread then
reacquires the device and releases the held read.

On correct code, the audio thread leaves its inner loop and starts a new
stream, and the recovery log appears again. If the audio thread misses the
device state change, the recovery log does not appear again.
"""

import logging
import os
import subprocess
import tempfile

from twisted.internet import defer, reactor
from twisted.python.failure import Failure

from asterisk.test_case import TestCaseModule


LOGGER = logging.getLogger(__name__)

CHANNEL = 'SimpleUSB/usb'
DEVICE_ASSIGNED = 'Device [usb] is assigned to device=1-1.2:1.0 card=0'
TUNE_ASSIGNED = 'Current setting on Rx Channel is 450'
FAULT_WAIT = 'Channel usb: No matching USB radio device is currently available'
RECOVERY = 'Channel usb: USB radio device recovered (1-1.2:1.0)'
AUDIO_WATCHDOG = ('Channel usb: Audio process has died or is not '
                  'responding.')
POLL_INTERVAL = 0.05
POLL_TIMEOUT = 10


class SimpleUsbFastReconnectTest(TestCaseModule):
    """Disconnect and reconnect the mocked device while a read is blocked."""

    def __init__(self, test_path='', test_config=None):
        self._temporary_directory = tempfile.TemporaryDirectory()
        self._state_path = os.path.join(
            self._temporary_directory.name, 'usb_state')
        self._event_path = os.path.join(
            self._temporary_directory.name, 'usb_events')
        self._write_state(False)

        shim_c = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), '..', 'usb_mock',
            'usb_mock_shim.c')
        shim_so = os.path.join(
            self._temporary_directory.name, 'usb_mock_shim.so')
        subprocess.run(
            ['gcc', '-shared', '-fPIC', shim_c, '-o', shim_so],
            check=True,
        )

        self._saved_env = {}
        self._set_env('LD_PRELOAD', self._preload_value(shim_so))
        self._set_env('SIMPLEUSB_MOCK_STATE', self._state_path)
        self._set_env('SIMPLEUSB_MOCK_HOLD_READ', '1')
        self._set_env('SIMPLEUSB_MOCK_EVENT_FILE', self._event_path)

        try:
            super().__init__(test_path, test_config)
        except Exception:
            self._cleanup(None)
            raise
        self.register_stop_observer(self._cleanup)

    def _preload_value(self, shim_so):
        original = os.environ.get('LD_PRELOAD')
        if original:
            return '%s:%s' % (shim_so, original)
        return shim_so

    def _set_env(self, key, value):
        self._saved_env.setdefault(key, os.environ.get(key))
        os.environ[key] = value

    def _write_state(self, present):
        temp_path = self._state_path + '.tmp'
        with open(temp_path, 'w') as state_file:
            state_file.write('1' if present else '0')
        os.replace(temp_path, self._state_path)

    def _cleanup(self, result):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._temporary_directory.cleanup()
        return result

    def ami_connect(self, ami):
        deferred = self.run_test(ami)
        deferred.addErrback(self.on_failure)

    def on_failure(self, failure):
        LOGGER.error('chan_simpleusb fast reconnect test failed: %s',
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

    def poll_log(self, messages_path, text, count, context):
        """Wait until the Asterisk messages log contains text count times."""
        return self._poll_file(
            messages_path, context,
            lambda content: content.count(text) >= count,
            lambda content: 'expected %d log matches for %r, got %d'
            % (count, text, content.count(text)))

    def poll_event(self, name, context):
        """Wait until the shim event file contains the name."""
        return self._poll_file(
            self._event_path, context,
            lambda content: ('%s\n' % name) in (content + '\n'),
            lambda content: 'expected event %r in %r' % (name, content))

    def _poll_file(self, path, context, is_done, describe):
        deferred = defer.Deferred()
        deadline = reactor.seconds() + POLL_TIMEOUT

        def attempt():
            if self._stopping or deferred.called:
                return
            try:
                with open(path, 'r', errors='ignore') as item:
                    content = item.read()
            except OSError:
                content = ''
            if is_done(content):
                if not deferred.called:
                    deferred.callback(content)
                return
            if reactor.seconds() >= deadline:
                if not deferred.called:
                    deferred.errback(Failure(AssertionError(
                        '%s: %s' % (context, describe(content)))))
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
        channel_deferred = self.wait_for_event(
            ami, 'Newchannel',
            lambda event: event.get('channel') == CHANNEL)
        response = yield ami.sendDeferred({
            'action': 'Originate',
            'channel': CHANNEL,
            'application': 'Wait',
            'data': '60',
            'async': 'true',
        })
        if response.get('response') != 'Success':
            raise AssertionError('Originate failed: %r' % (response,))
        channel_event = yield channel_deferred
        channel = channel_event['channel']
        messages_path = self.ast[0].get_path('astlogdir', 'messages.txt')

        # Start disconnected, then connect the mocked device.
        yield self.poll_log(messages_path, FAULT_WAIT, 1, 'initial fault')
        self._write_state(True)
        yield self.poll_log(messages_path, RECOVERY, 1, 'connect recovery')
        yield self.poll_cli(ami, 'susb active show', DEVICE_ASSIGNED,
                            'connect active show')
        yield self.poll_cli(ami, 'susb tune rx', TUNE_ASSIGNED,
                            'connect tune rx')

        # Disconnect the device while the audio thread reads. Connect it again
        # as soon as the read blocks, before the HID thread reviews the stall.
        self._write_state(False)
        yield self.poll_event('read_blocked', 'disconnect read')
        self._write_state(True)
        yield self.poll_event('hid_ready', 'fast reconnect')

        # The HID thread sees the stalled audio thread and reacquires the
        # device. The audio thread must restart its stream after that.
        yield self.poll_log(messages_path, AUDIO_WATCHDOG, 1,
                            'audio watchdog')
        yield self.poll_log(messages_path, RECOVERY, 2,
                            'fast reconnect recovery')
        yield self.poll_cli(ami, 'susb active show', DEVICE_ASSIGNED,
                            'fast reconnect active show')
        yield self.poll_cli(ami, 'susb tune rx', TUNE_ASSIGNED,
                            'fast reconnect tune rx')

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
