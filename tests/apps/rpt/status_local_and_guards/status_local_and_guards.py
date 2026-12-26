"""Test rpt cmd <node> status 13, 14, invalid status, and disable guards."""

import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rpt_test_common import RptTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class StatusLocalAndGuardsTest(RptTestBase):
    """Verify LOCALSTATUS, LOCALFULLSTATUS, default error, and disable guards."""

    def start(self, ami):
        self.wait_for_ready(('123', '456', '654', '789'), self._connect_topology)

    def _connect_topology(self):
        # 456 connects to 123 (T), 789 (R), and 654 (local monitor L).
        self.connect_links(
            '456', ((3, '123'), (2, '789'), (18, '654')),
            lambda: self.wait_for_log(
                r'node 123 received node list L R789 from node 456',
                '123 receives transitive link R789',
                lambda _m: self._step_status13_456(),
                timeout=15.0))

    def _verify_local_status(self, label, cmd, mode, src_node,
                             required_sounds, forbidden_sounds, next_fn):
        offset = len(self.read_full_log())

        def _wait_sounds(remaining):
            if not remaining:
                # Allow any stray link frame or extra sound to flush.
                self.call_later(0.5, _check_forbidden)
                return
            sound = remaining[0]
            # Match either live playback ("Playing 'rpt/...'") or missing-sound
            # environments without rpt-sounds ("File rpt/... does not exist").
            self.wait_for_log(
                r"(?:Playing '|File )%s\b" % re.escape(sound),
                '%s plays %s' % (label, sound),
                lambda _m: _wait_sounds(remaining[1:]),
                start_offset=offset,
                timeout=15.0)

        def _check_forbidden():
            forbidden = [r"Received text over link: 'T %s " % re.escape(src_node)]
            forbidden.extend(
                r"(?:Playing '|File )%s\b" % re.escape(sound)
                for sound in forbidden_sounds)
            self.expect_log_absent(
                forbidden, label,
                lambda: (LOGGER.info('%s passed', label), next_fn()),
                start_offset=offset, delay=0.5, use_regex=True)

        self.send_rpt_cmd(cmd, lambda _o:
            self.wait_for_telemetry_mode(
                mode, label + ' mode=' + mode,
                lambda _m: _wait_sounds(list(required_sounds)),
                start_offset=offset))

    def _step_status13_456(self):
        # status 13 on 456 reports T123, R789, and L654 locally.
        self._verify_local_status(
            'status 13 on 456', 'rpt cmd 456 status 13', 'LOCALSTATUS', '456',
            ('rpt/transceive', 'rpt/monitor', 'rpt/localmonitor'), (),
            self._step_status14_456)

    def _step_status14_456(self):
        # status 14 on 456 omits local monitor L654.
        self._verify_local_status(
            'status 14 on 456', 'rpt cmd 456 status 14', 'LOCALFULLSTATUS', '456',
            ('rpt/transceive', 'rpt/monitor'), ('rpt/localmonitor',),
            self._step_status13_123)

    def _step_status13_123(self):
        # status 13 on 123 reports adjacent T456 only (no transitive R789).
        self._verify_local_status(
            'status 13 on 123', 'rpt cmd 123 status 13', 'LOCALSTATUS', '123',
            ('rpt/transceive',), ('rpt/monitor', 'rpt/localmonitor'),
            self._step_status14_123)

    def _step_status14_123(self):
        # status 14 on 123 includes transitive R789 and omits L654.
        self._verify_local_status(
            'status 14 on 123', 'rpt cmd 123 status 14', 'LOCALFULLSTATUS', '123',
            ('rpt/transceive', 'rpt/monitor'), ('rpt/localmonitor',),
            self._step_invalid_status)

    def _step_invalid_status(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 status 98', lambda _o:
            self.wait_for_log(
                r'@@@@ status param = 98,',
                'status 98 invoked',
                lambda _m: self.expect_log_absent(
                    'Tracepoint rpt_telemetry() entered',
                    'status 98 (invalid)',
                    lambda: (LOGGER.info('status 98 (invalid) passed (no telemetry)'),
                             self._step_userfundisable()),
                    start_offset=offset),
                start_offset=offset))

    def _assert_status3_blocked(self, label, next_fn):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 status 3', lambda _o:
            self.expect_log_absent(
                ('@@@@ status param = 3,', 'mode=STATS_VERSION'),
                '%s status 3 guard' % label,
                lambda: (LOGGER.info('%s: status 3 blocked as expected', label),
                         next_fn()),
                start_offset=offset))

    def _step_userfundisable(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 cop 18', lambda _o:
            self.wait_for_telemetry_mode(
                'ARB_ALPHA', 'cop 18 userfundisable',
                lambda _m: self._assert_status3_blocked(
                    'userfundisable', self._step_userfunenable),
                start_offset=offset))

    def _step_userfunenable(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 cop 17', lambda _o:
            self.wait_for_telemetry_mode(
                'ARB_ALPHA', 'cop 17 userfunenable',
                lambda _m: self._step_txdisable(),
                start_offset=offset))

    def _step_txdisable(self):
        # cop 3 sets txdisable=1 without emitting telemetry; wait briefly so
        # cmdAction returns to idle before sending status 3.
        self.send_rpt_cmd('rpt cmd 456 cop 3', lambda _o:
            self.call_later(0.3, lambda: self._assert_status3_blocked(
                'txdisable', self._step_txenable_and_verify)))

    def _step_txenable_and_verify(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 cop 2', lambda _o:
            self.wait_for_telemetry_mode(
                'ARB_ALPHA', 'cop 2 txenable',
                lambda _m: self._step_status3_restored(),
                start_offset=offset))

    def _step_status3_restored(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 status 3', lambda _o:
            self.wait_for_link_text(
                r'T 456 STATS_VERSION,(\d+\.\d+)',
                'status 3 after re-enabling',
                lambda m: (LOGGER.info('status 3 restored: STATS_VERSION,%s',
                                       m.group(1)),
                           self.pass_test()),
                start_offset=offset))
