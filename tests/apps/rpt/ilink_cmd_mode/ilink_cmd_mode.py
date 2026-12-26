"""Test ilink 4 (enter command mode)."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ilink_common import IlinkTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class IlinkCmdModeTest(IlinkTestBase):
    """Exercise ilink 4 positive and negative paths."""

    def start(self, ami):
        self.wait_for_ready(('123', '456'), self._step_no_links)

    def _step_no_links(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 123', lambda _o:
            self.wait_for_log(
                r'@@@@ ilink param = 4,123,',
                'ilink 4 invoked with no links',
                lambda _m: self.call_later(
                    0.5, lambda: self._after_no_links(offset)),
                start_offset=offset))

    def _after_no_links(self, offset):
        chunk = self.read_full_log()[offset:]
        # With no links, send_tele_link() queues no 'T 456 REMGO' frame, so
        # check the unconditional rpt_telemetry() entry tracepoint instead.
        if 'mode=REMGO' in chunk:
            self.fail('ilink 4 entered REMGO telemetry with no active links')
            return
        LOGGER.info('ilink 4 with no links correctly did not enter REMGO')
        self.send_rpt_cmd('rpt cmd 456 ilink 3 123', lambda _o:
            self.wait_for_vars(
                '456', {'RPT_ALINKS': '1,123TU'},
                'connect 456->123', lambda _v: self._step_unknown_node()))

    def _step_unknown_node(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 999', lambda _o:
            self.call_later(0.5, lambda: self._after_unknown_node(offset)))

    def _after_unknown_node(self, offset):
        chunk = self.read_full_log()[offset:]
        if 'T 456 REMGO' in chunk:
            self.fail('ilink 4 sent REMGO for unknown node 999')
            return
        LOGGER.info('ilink 4 with unknown node 999 correctly did not send REMGO')
        self._step_self()

    def _step_self(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 456', lambda _o:
            self.wait_for_log(
                r"Received text over link: 'T 456 REMALREADY'",
                'ilink 4 self REMALREADY',
                lambda _m: self._step_enter(),
                start_offset=offset))

    def _step_enter(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 123', lambda _o:
            self.wait_for_log(
                r"Received text over link: 'T 456 REMGO'",
                'ilink 4 enter cmd mode REMGO',
                lambda _m: self._step_already(),
                start_offset=offset))

    def _step_already(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 4 123', lambda _o:
            self.wait_for_log(
                r"Received text over link: 'T 456 REMALREADY'",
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
            self.wait_for_log(
                r"Received text over link: 'T 456 REMGO'",
                'ilink 4 0 re-enter cmd mode REMGO',
                lambda _m: (LOGGER.info('All ilink 4 command mode steps passed'),
                            self.pass_test()),
                start_offset=offset))
