"""Test ilink 4 (enter command mode)."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rpt_test_common import RptTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class IlinkCmdModeTest(RptTestBase):
    """Exercise ilink 4 positive and negative paths."""

    def start(self, ami):
        self.wait_for_ready(('123', '456'), self._step_no_links)

    def _step_no_links(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 123', lambda _o:
            self.wait_for_log(
                r'@@@@ ilink param = 4,123,',
                'ilink 4 invoked with no links',
                # With no links, send_tele_link() queues no 'T 456 REMGO' frame, so
                # check the unconditional rpt_telemetry() entry tracepoint instead.
                lambda _m: self.expect_log_absent(
                    'mode=REMGO', 'ilink 4 with no links',
                    self._after_no_links, start_offset=offset, delay=0.5),
                start_offset=offset))

    def _after_no_links(self):
        LOGGER.info('ilink 4 with no links correctly did not enter REMGO')
        self.connect_links('456', ((3, '123'),), self._step_unknown_node)

    def _step_unknown_node(self):
        # Use a 6-digit unknown node so strlen >= longestnode (at least
        # rpt_max_dns_node_length == 6 even with file-only lookup) and
        # rpt_find_node() returns RPT_NODE_NOT_FOUND instead of RPT_CONTINUE.
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 999999', lambda _o:
            self.wait_for_log(
                r'@@@@ ilink param = 4,999999,',
                'ilink 4 unknown node 999999 invoked',
                lambda _m: self.wait_for_telemetry_mode(
                    'REMNOTFOUND', 'ilink 4 unknown node 999999 REMNOTFOUND',
                    lambda _m2: self.expect_log_absent(
                        'mode=REMGO', 'ilink 4 unknown node 999999',
                        lambda: (LOGGER.info(
                            'ilink 4 with unknown node 999999 correctly emitted '
                            'REMNOTFOUND, not REMGO'),
                                 self._step_self()),
                        start_offset=offset, delay=0),
                    start_offset=offset),
                start_offset=offset))

    def _step_self(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 456', lambda _o:
            self.wait_for_link_text(
                'T 456 REMALREADY',
                'ilink 4 self REMALREADY',
                lambda _m: self._step_enter(),
                start_offset=offset))

    def _step_enter(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 123', lambda _o:
            self.wait_for_link_text(
                'T 456 REMGO',
                'ilink 4 enter cmd mode REMGO',
                lambda _m: self._step_already(),
                start_offset=offset))

    def _step_already(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 123', lambda _o:
            self.wait_for_link_text(
                'T 456 REMALREADY',
                'ilink 4 already in cmd mode REMALREADY',
                lambda _m: self._step_exit_and_reenter_zero(),
                start_offset=offset))

    def _step_exit_and_reenter_zero(self):
        # Exit command mode using '#', then re-enter using node '0' (lastlinknode).
        self.send_cli('rpt fun 456 #', lambda _out, _resp:
            self.call_later(0.5, self._step_enter_zero))

    def _step_enter_zero(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 0', lambda _o:
            self.wait_for_link_text(
                'T 456 REMGO',
                'ilink 4 0 re-enter cmd mode REMGO',
                lambda _m: (LOGGER.info('All ilink 4 command mode steps passed'),
                            self.pass_test()),
                start_offset=offset))
