"""Test ilink 5 (status), 15 (full status), and 7 (last node to key up)."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rpt_test_common import RptTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


def _status_nodes(payload):
    """Extract node entries from ``STATUS,<node>,<callmode>,n1,n2,...``."""
    parts = payload.split(',')
    return set(parts[3:]) if len(parts) > 3 else set()


class IlinkStatusAndTelemetryTest(RptTestBase):
    """Verify ilink 5, ilink 15, and ilink 7 telemetry payloads."""

    def start(self, ami):
        self.wait_for_ready(('123', '654', '456', '789'), self._connect_topology)

    def _connect_topology(self):
        # 456 connects to 123 (T), 789 (R), and 654 (local monitor L).
        self.connect_links(
            '456', ((3, '123'), (2, '789'), (18, '654')),
            lambda: self.wait_for_log(
                r'node 123 received node list L R789 from node 456',
                '123 receives transitive link R789 from 456',
                lambda _m: self._step_ilink5_456(),
                timeout=15.0))

    def _expect_status(self, node, ilink_cmd, mode, label, check_fn):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd %s ilink %s' % (node, ilink_cmd), lambda _o:
            self.wait_for_telemetry_mode(
                mode, label + ' mode=' + mode,
                lambda m: self.wait_for_link_text(
                    r'T %s (STATUS,%s,[^\']+)' % (node, node),
                    label,
                    lambda m2: check_fn(m2.group(1)),
                    start_offset=offset + m.end()),
                start_offset=offset))

    def _step_ilink5_456(self):
        self._expect_status('456', 5, 'STATUS', 'ilink 5 on 456',
                            self._check_ilink5_456)

    def _check_ilink5_456(self, payload):
        nodes = _status_nodes(payload)
        expected = {'T123', 'R789', 'L654'}
        if nodes != expected:
            self.fail('ilink 5 on 456 mismatch: got %r (%s), expected %r' %
                      (nodes, payload, expected))
            return
        LOGGER.info('ilink 5 on 456 passed: %s', payload)
        self._step_ilink15_456()

    def _step_ilink15_456(self):
        self._expect_status('456', 15, 'FULLSTATUS', 'ilink 15 on 456',
                            self._check_ilink15_456)

    def _check_ilink15_456(self, payload):
        nodes = _status_nodes(payload)
        expected = {'T123', 'R789'}
        if nodes != expected:
            self.fail('ilink 15 on 456 mismatch: got %r (%s), expected %r' %
                      (nodes, payload, expected))
            return
        LOGGER.info('ilink 15 on 456 passed: %s', payload)
        self._step_ilink5_123()

    def _step_ilink5_123(self):
        self._expect_status('123', 5, 'STATUS', 'ilink 5 on 123 (adjacent only)',
                            self._check_ilink5_123)

    def _check_ilink5_123(self, payload):
        nodes = _status_nodes(payload)
        expected = {'T456'}
        if nodes != expected:
            self.fail('ilink 5 on 123 mismatch: got %r (%s), expected %r' %
                      (nodes, payload, expected))
            return
        LOGGER.info('ilink 5 on 123 passed: %s', payload)
        self._step_ilink15_123()

    def _step_ilink15_123(self):
        self._expect_status('123', 15, 'FULLSTATUS', 'ilink 15 on 123 (full transitive)',
                            self._check_ilink15_123)

    def _check_ilink15_123(self, payload):
        nodes = _status_nodes(payload)
        if 'T456' not in nodes or not any(n.endswith('789') for n in nodes):
            self.fail('ilink 15 on 123 missing 456 or transitive 789: %r (%s)' %
                      (nodes, payload))
            return
        if any(n.endswith('654') for n in nodes):
            self.fail('ilink 15 on 123 unexpectedly exposed local monitor 654: %s'
                      % payload)
            return
        LOGGER.info('ilink 15 on 123 passed: %s', payload)
        self._step_ilink7()

    def _step_ilink7(self):
        # Key node 123 via a phone-mode call sending *99 (cop,6 -> DC_DOKEY).
        offset = len(self.read_full_log())
        deferred = self._ami.originate(
            channel='Local/123@phone',
            context='keyer',
            exten='s',
            priority='1',
            timeout=15,
            nowait=True)
        deferred.addErrback(lambda f: self.fail(
            'Could not originate keyer call to 123: %s' % f.getErrorMessage()))

        self.wait_for_log(
            r'EventValue:\s+[^\r\n]*123TK',
            '456 sees node 123 key up (123TK)',
            lambda _m: self._send_ilink7(),
            start_offset=offset,
            timeout=15.0)

    def _send_ilink7(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 7', lambda _o:
            self.wait_for_link_text(
                'T 456 LASTNODEKEY,123',
                'ilink 7 LASTNODEKEY,123',
                lambda _m: (LOGGER.info('ilink 7 passed: LASTNODEKEY,123'),
                            self.pass_test()),
                start_offset=offset))
