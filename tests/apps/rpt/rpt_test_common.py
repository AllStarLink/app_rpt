"""Shared helpers for the app_rpt Asterisk testsuite tests."""

import logging
import os
import re

from asterisk.test_case import TestCaseModule
from twisted.internet import reactor


LOGGER = logging.getLogger(__name__)


def parse_rpt_variables(output):
    """Parse ``rpt show variables <node>`` CLI output into a dict."""
    variables = {}
    for line in output.splitlines():
        line = line.strip()
        if '=' in line:
            key, value = line.split('=', 1)
            variables[key.strip()] = value.strip()
    return variables


def parse_rpt_stats(output):
    """Parse ``rpt stats <node>`` dotted key/value lines into a dict."""
    stats = {}
    for line in output.splitlines():
        if '.: ' in line:
            key, val = line.split('.: ', 1)
            stats[key.rstrip('.').strip()] = val.strip()
    return stats


def parse_lstats(output):
    """Parse ``rpt lstats <node>`` CLI output into a dict keyed by node."""
    links = {}
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith('NODE') or line.startswith('----'):
            continue
        parts = line.split()
        if len(parts) < 6:
            continue
        node = parts[0]
        direction = parts[3]
        state_text = ' '.join(parts[5:])
        permanent = '(permanent)' in state_text
        state = state_text.replace('(permanent)', '').strip()
        links[node] = {
            'direction': direction,
            'state': state,
            'permanent': permanent,
            'raw': line,
        }
    return links


class RptTestBase(TestCaseModule):
    """Base TestCaseModule for asynchronous AMI-driven app_rpt tests."""

    def __init__(self, test_path='', test_config=None):
        super().__init__(test_path, test_config)
        self._ami = None
        self._timers = []
        self._failed = False

    def ami_connect(self, ami):
        if ami.id != 0:
            return
        self._ami = ami
        self.send_cli(
            'core set debug 7 app_rpt.so',
            lambda _o, _r: self.send_cli(
                'core set verbose 5',
                lambda _o2, _r2: self.start(ami)))

    def start(self, ami):
        """Override in subclasses to begin the test once AMI is connected."""

    def call_later(self, delay, func, *args, **kwargs):
        if self._stopping:
            return None
        timer = reactor.callLater(delay, func, *args, **kwargs)
        self._timers.append(timer)
        return timer

    def cancel_timers(self):
        for timer in self._timers:
            if timer.active():
                timer.cancel()
        self._timers.clear()

    def send_cli(self, command, callback, errback=None):
        """Run an Asterisk CLI command asynchronously and pass output to callback."""
        if self._stopping:
            return None
        deferred = self.ast[0].cli_exec(command)

        def _on_resp(result):
            if self._stopping:
                return
            output = result.output if hasattr(result, 'output') else str(result)
            if isinstance(output, bytes):
                output = output.decode('utf-8', errors='replace')
            exitcode = getattr(result, 'exitcode', 0)
            response = {'response': 'Success' if exitcode == 0 else 'Error'}
            callback(output, response)

        def _on_err(failure):
            if self._stopping:
                return
            if errback:
                errback(failure)
            else:
                self.fail('CLI command %r failed: %s' % (command, failure))

        deferred.addCallbacks(_on_resp, _on_err)
        return deferred

    def send_rpt_cmd(self, command, callback=None, timeout=10.0):
        """Send ``rpt cmd ...``, retrying pre-queue node rejections.

        Retries only ``is not ready``, ``Unknown node number``, and
        ``is busy`` rejections. All three occur before ``cmdAction`` is
        queued, so retrying cannot duplicate an accepted command.
        """
        deadline = reactor.seconds() + timeout

        def _attempt():
            if self._stopping:
                return

            def _on_resp(output, response):
                text = output.strip()
                if ('is not ready' in text or
                        'Unknown node number' in text or
                        'is busy' in text):
                    if reactor.seconds() >= deadline:
                        self.fail('Timed out waiting for node to accept %r: %s'
                                  % (command, text))
                        return
                    self.call_later(0.1, _attempt)
                    return
                if response.get('response') != 'Success':
                    self.fail('Command %r failed: %s (%s)' %
                              (command, response.get('response'), text))
                    return
                LOGGER.debug('Executed %r -> %r', command, text)
                if callback:
                    callback(text)

            self.send_cli(command, _on_resp)

        _attempt()

    def wait_for_stats(self, node, expected, description, callback,
                       timeout=10.0, interval=0.1):
        """Poll ``rpt stats <node>`` until all expected key/value pairs match."""
        deadline = reactor.seconds() + timeout
        last_seen = {}

        def _poll():
            if self._stopping:
                return

            def _on_resp(output, _response):
                nonlocal last_seen
                actual = parse_rpt_stats(output)
                last_seen = actual
                if all(actual.get(k) == v for k, v in expected.items()):
                    callback(actual)
                    return
                if reactor.seconds() >= deadline:
                    self.fail('%s: timed out waiting for stats %r '
                              '(last seen: %r)' %
                              (description, expected,
                               {k: last_seen.get(k) for k in expected}))
                    return
                self.call_later(interval, _poll)

            self.send_cli('rpt stats %s' % node, _on_resp)

        _poll()

    def get_rpt_vars(self, node, callback):
        """Fetch and parse ``rpt show variables <node>``."""
        def _on_resp(output, _response):
            callback(parse_rpt_variables(output))

        self.send_cli('rpt show variables %s' % node, _on_resp)

    def get_lstats(self, node, callback):
        """Fetch and parse ``rpt lstats <node>``."""
        def _on_resp(output, _response):
            callback(parse_lstats(output))

        self.send_cli('rpt lstats %s' % node, _on_resp)

    def wait_for_vars(self, node, expected, description, callback,
                      timeout=10.0, interval=0.1):
        """Poll ``rpt show variables <node>`` until expected pairs match."""
        deadline = reactor.seconds() + timeout
        last_seen = {}

        def _poll():
            if self._stopping:
                return

            def _on_vars(actual):
                nonlocal last_seen
                last_seen = actual
                if all(actual.get(k) == v for k, v in expected.items()):
                    callback(actual)
                    return
                if reactor.seconds() >= deadline:
                    self.fail('%s: timed out waiting for node %s vars %r '
                              '(last seen: %r)' %
                              (description, node, expected,
                               {k: last_seen.get(k) for k in expected}))
                    return
                self.call_later(interval, _poll)

            self.get_rpt_vars(node, _on_vars)

        _poll()

    def wait_for_lstats(self, node, predicate, description, callback,
                        timeout=10.0, interval=0.1):
        """Poll ``rpt lstats <node>`` until predicate(links) is truthy."""
        deadline = reactor.seconds() + timeout
        last_seen = {}

        def _poll():
            if self._stopping:
                return

            def _on_links(links):
                nonlocal last_seen
                last_seen = links
                if predicate(links):
                    callback(links)
                    return
                if reactor.seconds() >= deadline:
                    self.fail('%s: timed out waiting for node %s lstats '
                              '(last seen: %r)' %
                              (description, node, last_seen))
                    return
                self.call_later(interval, _poll)

            self.get_lstats(node, _on_links)

        _poll()

    def full_log_path(self):
        return os.path.join(
            self.ast[0].base, 'var', 'log', 'asterisk', 'full.txt')

    def read_full_log(self):
        path = self.full_log_path()
        try:
            with open(path, 'r', errors='replace') as fh:
                return fh.read()
        except OSError:
            return ''

    def wait_for_log(self, pattern, description, callback,
                     start_offset=0, timeout=10.0, interval=0.1, flags=0):
        """Poll Asterisk full.txt from start_offset until regex matches."""
        regex = re.compile(pattern, flags)
        deadline = reactor.seconds() + timeout

        def _poll():
            if self._stopping:
                return
            content = self.read_full_log()[start_offset:]
            match = regex.search(content)
            if match:
                callback(match)
                return
            if reactor.seconds() >= deadline:
                self.fail('%s: timed out waiting for log pattern %r' %
                          (description, pattern))
                return
            self.call_later(interval, _poll)

        _poll()

    def wait_for_telemetry_mode(self, mode, description, callback,
                                start_offset=0, timeout=10.0):
        """Wait for ``rpt_telemetry()`` entry tracepoint for ``mode``."""
        pattern = r'Tracepoint rpt_telemetry\(\) entered mode=%s\b' % re.escape(mode)
        self.wait_for_log(
            pattern, description, callback,
            start_offset=start_offset, timeout=timeout)

    def wait_for_link_text(self, payload_pattern, description, callback,
                           start_offset=0, timeout=10.0, flags=0):
        """Wait for ``Received text over link: '<payload_pattern>'``."""
        pattern = r"Received text over link: '%s'" % payload_pattern
        self.wait_for_log(
            pattern, description, callback,
            start_offset=start_offset, timeout=timeout, flags=flags)

    def expect_log_absent(self, forbidden, description, callback,
                          start_offset=0, delay=0.4, use_regex=False):
        """Wait ``delay`` seconds and fail if any forbidden pattern appears."""
        patterns = [forbidden] if isinstance(forbidden, str) else list(forbidden)

        def _check():
            chunk = self.read_full_log()[start_offset:]
            for pat in patterns:
                found = re.search(pat, chunk) if use_regex else (pat in chunk)
                if found:
                    self.fail('%s: unexpected log match %r' % (description, pat))
                    return
            callback()

        self.call_later(delay, _check)

    def connect_links(self, node, links, callback, timeout=10.0):
        """Connect ``node`` to each ``(ilink_cmd, peer)`` sequentially.

        Waits for each peer to reach ``ESTABLISHED`` in ``rpt lstats <node>``
        before issuing the next command so ``cmdAction`` is never busy.
        """
        remaining = list(links)

        def _next():
            if not remaining:
                callback()
                return
            ilink_cmd, peer = remaining.pop(0)
            self.send_rpt_cmd(
                'rpt cmd %s ilink %s %s' % (node, ilink_cmd, peer),
                lambda _o: self.wait_for_lstats(
                    node,
                    lambda l: l.get(peer, {}).get('state') == 'ESTABLISHED',
                    'connect %s->%s' % (node, peer),
                    lambda _l: _next(),
                    timeout=timeout),
                timeout=timeout)

        _next()

    def wait_for_ready(self, nodes, callback, timeout=10.0):
        """Wait until every node in ``nodes`` accepts ``rpt show variables``."""
        remaining = list(nodes)

        def _next():
            if not remaining:
                callback()
                return
            node = remaining[0]
            self.wait_for_vars(
                node, {'RPT_NUMLINKS': '0'},
                'startup ready check for %s' % node,
                lambda _v: (remaining.pop(0), _next()),
                timeout=timeout)

        _next()

    def pass_test(self):
        if self._stopping or self._failed:
            return
        self.cancel_timers()
        self.set_passed(True)
        self.stop_reactor()

    def fail(self, message):
        if self._stopping or self._failed:
            return
        self._failed = True
        LOGGER.error('FAIL: %s', message)
        self.cancel_timers()
        self.set_passed(False)
        self.stop_reactor()

    def on_reactor_timeout(self):
        LOGGER.error('FAIL: reactor timeout')
        self._failed = True
        self.cancel_timers()
        self.set_passed(False)
