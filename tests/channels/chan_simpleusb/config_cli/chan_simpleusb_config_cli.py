"""Event-driven test for chan_simpleusb configuration and CLI handling.

Every step is triggered by an AMI command response, or by a module Load,
Unload or Reload event. No fixed sleeps are used.
"""

import logging
import os

from twisted.internet import defer

from asterisk.test_case import TestCaseModule


LOGGER = logging.getLogger(__name__)

MODULE = 'chan_simpleusb.so'

USB_INITIAL_CSV = [
    460, 470, 0, 1, 0, 1, 1, 0, 3, 1, 10, 12,
]
USB2_INITIAL_CSV = [
    520, 530, 0, 0, 0, 1, 0, 1, 4, 2, 15, 20,
]
USB2_CHANGED_CSV = [
    520, 530, 1, 1, 1, 0, 1, 0, 4, 2, 45, 50,
]
USB2_RELOADED_CSV = [
    520, 530, 0, 1, 1, 0, 1, 0, 4, 2, 45, 50,
]


def parse_config_file(path):
    """Parse an Asterisk config file into a section -> option dict."""
    sections = {}
    current = None
    with open(path, 'r') as config_file:
        for raw_line in config_file:
            line = raw_line.strip()
            if not line or line.startswith(';'):
                continue
            if line.startswith('[') and line.endswith(']'):
                current = line[1:-1].strip()
                sections.setdefault(current, {})
                continue
            if current is None or '=' not in line:
                continue
            key, value = line.split('=', 1)
            value = value.split(';', 1)[0].strip()
            sections[current][key.strip().lower()] = value
    return sections


class SimpleUsbConfigCliTest(TestCaseModule):
    """Check chan_simpleusb config, CLI, reload and module lifecycle."""

    def __init__(self, test_path='', test_config=None):
        super().__init__(test_path, test_config)

    def ami_connect(self, ami):
        deferred = self.run_test(ami)
        deferred.addErrback(self.on_failure)

    def on_failure(self, failure):
        LOGGER.error('chan_simpleusb test failed: %s', failure.getErrorMessage())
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

    def cli_exec(self, command):
        """Run one local Asterisk CLI command, triggered by its exit."""
        def check_result(result):
            if result.exitcode != 0:
                raise AssertionError(
                    'CLI command %r failed with exit code %s: %s'
                    % (command, result.exitcode, result.output))
            return result.output

        deferred = self.ast[0].cli_exec(command)
        deferred.addCallback(check_result)
        return deferred

    def wait_for_event(self, ami, event_name, predicate):
        """Return a Deferred fired by the first matching AMI event."""
        deferred = defer.Deferred()

        def handler(ami_obj, event):
            if predicate(event):
                ami_obj.deregisterEvent(event_name, handler)
                if not deferred.called:
                    deferred.callback(event)
            return ami_obj, event

        ami.registerEvent(event_name, handler)
        return deferred

    def expect_in(self, text, expected, context):
        if expected not in text:
            raise AssertionError(
                '%s: expected %r in output %r' % (context, expected, text))

    def parse_csv(self, output, context):
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if len(lines) != 1:
            raise AssertionError(
                '%s: expected one CSV line, got %r' % (context, output))
        try:
            return [int(value.strip()) for value in lines[0].split(',')]
        except ValueError:
            raise AssertionError(
                '%s: expected integer CSV values, got %r' % (context, output))

    def expect_csv(self, output, expected, context):
        values = self.parse_csv(output, context)
        if values != expected:
            raise AssertionError(
                '%s: expected CSV %r, got %r' % (context, expected, values))

    def expect_device_list(self, output, expected, context):
        devices = sorted(
            name.strip() for name in output.strip().split(',') if name.strip())
        if devices != sorted(expected):
            raise AssertionError(
                '%s: expected devices %r, got %r'
                % (context, sorted(expected), devices))

    @defer.inlineCallbacks
    def run_test(self, ami):
        # Initial module state and configuration conversion to CSV.
        output = yield self.cli(ami, 'susb active')
        self.expect_in(output, 'Active Simple USB Radio device is [usb].',
                       'initial active device')

        output = yield self.cli(ami, 'susb tune menu-support 1')
        self.expect_device_list(output, ['usb', 'usb2'],
                                'menu-support device list')

        output = yield self.cli(ami, 'susb tune menu-support 0')
        self.expect_csv(output, USB_INITIAL_CSV, 'usb initial settings')

        output = yield self.cli(ami, 'susb tune menu-support 0+4')
        self.expect_csv(output, USB_INITIAL_CSV + [450, 0, 0, 0],
                        'usb initial extended settings')

        # Switch active device and verify its independent configuration.
        output = yield self.cli(ami, 'susb active usb2')
        self.expect_in(output, 'Active (command) Simple USB Radio device set to [usb2]',
                       'set active device')

        output = yield self.cli(ami, 'susb active')
        self.expect_in(output, 'Active Simple USB Radio device is [usb2].',
                       'active device after switch')

        output = yield self.cli(ami, 'susb tune menu-support 3')
        self.expect_device_list(output, ['usb'],
                                'menu-support other device list')

        output = yield self.cli(ami, 'susb tune menu-support 0')
        self.expect_csv(output, USB2_INITIAL_CSV, 'usb2 initial settings')

        output = yield self.cli(ami, 'susb tune menu-support 0+4')
        self.expect_csv(output, USB2_INITIAL_CSV + [510, 0, 0, 0],
                        'usb2 initial extended settings')

        # CLI error handling must not change the selected device.
        output = yield self.cli(ami, 'susb active nosuch')
        self.expect_in(output, 'No device [nosuch] exists',
                       'unknown active device')
        output = yield self.cli(ami, 'susb active')
        self.expect_in(output, 'Active Simple USB Radio device is [usb2].',
                       'active device after unknown selection')

        output = yield self.cli(ami, 'susb tune swap usb2')
        self.expect_in(output, "You can't swap active device with itself!!",
                       'swap with self')
        output = yield self.cli(ami, 'susb tune swap nosuch')
        self.expect_in(output, 'USB Device nosuch not found', 'swap unknown')
        output = yield self.cli(ami, 'susb tune swap usb')
        self.expect_in(output,
                       'Both channels must have assigned USB devices before they can be swapped.',
                       'swap without hardware')
        output = yield self.cli(ami, 'susb tune rx 600')
        self.expect_in(output,
                       'Device usb2 is selected, the associated USB device string '
                       '1-1.3:1.0 was not found',
                       'tune rx without hardware')
        output = yield self.cli(ami, 'susb tune menu-support x')
        self.expect_in(output, 'Invalid Command', 'invalid menu command')

        # Reload with an unchanged config must emit a successful Reload event.
        reload_event = self.wait_for_event(
            ami, 'Reload',
            lambda event: (event.get('module') == MODULE and
                           event.get('status') == '0'))
        response = yield ami.sendDeferred({
            'action': 'Reload',
            'module': MODULE,
        })
        if response.get('response') != 'Success':
            raise AssertionError('Reload action failed: %r' % (response,))
        yield reload_event
        output = yield self.cli(ami, 'susb active')
        self.expect_in(output, 'Active Simple USB Radio device is [usb2].',
                       'active device after unchanged reload')
        output = yield self.cli(ami, 'susb tune menu-support 0')
        self.expect_csv(output, USB2_INITIAL_CSV, 'usb2 after unchanged reload')

        # Change runtime settings through the tune menu.
        changes = [
            ('k1', 'Echo Mode changed to Enabled'),
            ('m1', 'RxBoost changed to Enabled'),
            ('n1', 'Pre-emphasis changed to Enabled'),
            ('o0', 'De-emphasis changed to Disabled'),
            ('p1', 'PL Filter changed to Enabled'),
            ('q0', 'PTT mode changed to Ground'),
            ('r4', 'Carrier From changed to usbinvert'),
            ('s2', 'CTCSS From changed to usbinvert'),
            ('t45', 'RX On Delay From changed to 45'),
            ('u50', 'TX Off Delay From changed to 50'),
        ]
        for command, expected in changes:
            output = yield self.cli(ami, 'susb tune menu-support ' + command)
            self.expect_in(output, expected, 'menu-support ' + command)

        output = yield self.cli(ami, 'susb tune menu-support 0')
        self.expect_csv(output, USB2_CHANGED_CSV, 'usb2 changed settings')

        # Save the active device settings to simpleusb.conf.
        output = yield self.cli(ami, 'susb tune menu-support j')
        self.expect_in(output, 'Saved radio tuning settings to simpleusb.conf',
                       'save settings')

        config_path = os.path.join(self.ast[0].astetcdir, 'simpleusb.conf')
        with open(config_path, 'r') as config_file:
            saved_text = config_file.read()
        if '; preserve this comment' not in saved_text:
            raise AssertionError('save settings: config comments were not preserved')
        saved = parse_config_file(config_path)
        usb2 = saved.get('usb2', {})
        expected_saved = {
            'devstr': '1-1.3:1.0',
            'serial': 'TEST0002',
            'eeprom': '0',
            'rxmixerset': '510',
            'txmixaset': '520',
            'txmixbset': '530',
            'rxboost': 'yes',
            'preemphasis': 'yes',
            'deemphasis': 'no',
            'plfilter': 'yes',
            'invertptt': 'no',
            'carrierfrom': 'usbinvert',
            'ctcssfrom': 'usbinvert',
            'rxondelay': '45',
            'txoffdelay': '50',
        }
        for key, value in expected_saved.items():
            if usb2.get(key) != value:
                raise AssertionError(
                    'saved usb2 %s: expected %r, got %r'
                    % (key, value, usb2.get(key)))
        usb = saved.get('usb', {})
        if usb.get('rxmixerset') != '450' or usb.get('carrierfrom') != 'usb':
            raise AssertionError('saved usb section was changed: %r' % (usb,))

        # Unload the module, triggered by its Unload event.
        # The AMI Command action blacklists module load/unload, so use the
        # local CLI wrapper and still wait on the AMI Unload event.
        unload_event = self.wait_for_event(
            ami, 'Unload',
            lambda event: (event.get('module') == MODULE and
                           event.get('status') == 'Success'))
        yield self.cli_exec('module unload ' + MODULE)
        yield unload_event

        # Load the module again, triggered by its Load event.
        load_event = self.wait_for_event(
            ami, 'Load',
            lambda event: (event.get('module') == MODULE and
                           event.get('status') == 'Success'))
        yield self.cli_exec('module load ' + MODULE)
        yield load_event

        # The reloaded module must have exactly the configured devices and
        # must load the saved settings.
        output = yield self.cli(ami, 'susb tune menu-support 1')
        self.expect_device_list(output, ['usb', 'usb2'],
                                'device list after load')
        output = yield self.cli(ami, 'susb active')
        self.expect_in(output, 'Active Simple USB Radio device is [usb].',
                       'active device after load')

        output = yield self.cli(ami, 'susb active usb2')
        self.expect_in(output, 'Active (command) Simple USB Radio device set to [usb2]',
                       'set active device after load')
        output = yield self.cli(ami, 'susb tune menu-support 0')
        self.expect_csv(output, USB2_RELOADED_CSV,
                        'usb2 settings after load')

        output = yield self.cli(ami, 'susb active usb')
        self.expect_in(output, 'Active (command) Simple USB Radio device set to [usb]',
                       'set active device usb after load')
        output = yield self.cli(ami, 'susb tune menu-support 0')
        self.expect_csv(output, USB_INITIAL_CSV, 'usb settings after load')

        self.set_passed(True)
        self.stop_reactor()
