"""Test autopatchup and autopatchdn commands and disable guards."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rpt_test_common import RptTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class AutopatchTest(RptTestBase):
    """Verify autopatchup/autopatchdn lifecycle, quiet mode, and guards."""

    def start(self, ami):
        self.wait_for_ready(('123', '456'), self._connect)

    def _connect(self):
        self.connect_links('456', ((3, '123'),), self._step_dn_when_already_down)

    def _step_dn_when_already_down(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 autopatchdn', lambda _o:
            self.wait_for_log(
                r'@@@@ Autopatch down', 'autopatchdn when down',
                lambda _m: self.expect_log_absent(
                    'mode=TERM', 'autopatchdn when down',
                    lambda: (LOGGER.info('autopatchdn when down passed'),
                             self._step_up_quiet()),
                    start_offset=offset),
                start_offset=offset))

    def _step_up_quiet(self):
        cmd = ('rpt cmd 456 autopatchup '
               '"context=autopatch-test,exten=555,dialtime=5000,'
               'farenddisconnect=1,noct=1,quiet=1,voxalways=1"')
        self.send_rpt_cmd(cmd, lambda _o:
            self.wait_for_vars(
                '456', {'RPT_AUTOPATCHUP': '1'},
                'autopatchup quiet=1 brings patch up',
                lambda _v: self.wait_for_stats(
                    '456', {'Autopatch state': 'UP'},
                    'autopatchup quiet=1 stats UP',
                    lambda _s: (LOGGER.info('autopatchup quiet=1 passed'),
                                self._step_up_while_already_up()))))

    def _step_up_while_already_up(self):
        # Calling autopatchup again (with and without nostar) must keep patch up.
        self.send_rpt_cmd('rpt cmd 456 autopatchup nostar=1', lambda _o:
            self.send_rpt_cmd('rpt cmd 456 autopatchup', lambda _o2:
                self.wait_for_vars(
                    '456', {'RPT_AUTOPATCHUP': '1'},
                    'autopatchup while up stays up',
                    lambda _v: (LOGGER.info('autopatchup while up passed'),
                                self._step_dn_quiet()))))

    def _step_dn_quiet(self):
        # With quiet=1 from autopatchup, autopatchdn must not send TERM.
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 autopatchdn', lambda _o:
            self.wait_for_vars(
                '456', {'RPT_AUTOPATCHUP': '0'},
                'autopatchdn quiet=1 brings patch down',
                lambda _v: self.expect_log_absent(
                    ('mode=TERM', 'T 456 TERM'), 'autopatchdn quiet=1',
                    lambda: (LOGGER.info('autopatchdn quiet=1 passed (no TERM)'),
                             self._step_up_non_quiet()),
                    start_offset=offset)))

    def _step_up_non_quiet(self):
        cmd = 'rpt cmd 456 autopatchup "context=autopatch-test,exten=555"'
        self.send_rpt_cmd(cmd, lambda _o:
            self.wait_for_vars(
                '456', {'RPT_AUTOPATCHUP': '1'},
                'autopatchup non-quiet brings patch up',
                lambda _v: (LOGGER.info('autopatchup non-quiet passed'),
                            self._step_dn_non_quiet())))

    def _step_dn_non_quiet(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 autopatchdn', lambda _o:
            self.wait_for_vars(
                '456', {'RPT_AUTOPATCHUP': '0'},
                'autopatchdn non-quiet brings patch down',
                lambda _v: self.wait_for_link_text(
                    'T 456 TERM', 'autopatchdn non-quiet TERM',
                    lambda _m: (LOGGER.info('autopatchdn non-quiet TERM passed'),
                                self._step_autopatchdisable_guard()),
                    start_offset=offset)))

    def _step_autopatchdisable_guard(self):
        # cop 10 disables autopatch -> autopatchup must be rejected.
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 cop 10', lambda _o:
            self.wait_for_link_text(
                'T 456 ARB_ALPHA,APDIS', 'cop 10 autopatchdisable',
                lambda _m: self._assert_up_blocked_then_reenable(),
                start_offset=offset))

    def _assert_up_blocked_then_reenable(self):
        # Fence autopatchup with cop 9 (APENA) so cmdAction guarantees the
        # blocked autopatchup finished before checking log absence.
        offset = len(self.read_full_log())
        self.send_rpt_cmd(
            'rpt cmd 456 autopatchup "context=autopatch-test,exten=555,quiet=1"',
            lambda _o: self.send_rpt_cmd('rpt cmd 456 cop 9', lambda _o2:
                self.wait_for_link_text(
                    'T 456 ARB_ALPHA,APENA', 'cop 9 autopatchenable',
                    lambda _m: self.expect_log_absent(
                        '@@@@ Autopatch up',
                        'autopatchdisable blocks autopatchup',
                        lambda: (LOGGER.info('autopatchdisable blocked autopatchup'),
                                 self._step_txdisable_guard()),
                        start_offset=offset, delay=0),
                    start_offset=offset)))

    def _step_txdisable_guard(self):
        # Bring patch up, disable tx (cop 3), confirm autopatchdn is blocked,
        # re-enable tx (cop 2), then confirm autopatchdn succeeds.
        self.send_rpt_cmd(
            'rpt cmd 456 autopatchup "context=autopatch-test,exten=555,quiet=1"',
            lambda _o: self.wait_for_vars(
                '456', {'RPT_AUTOPATCHUP': '1'},
                'patch up before txdisable guard',
                lambda _v: self.send_rpt_cmd('rpt cmd 456 cop 3', lambda _o2:
                    self.wait_for_stats(
                        '456', {'System': 'DISABLED'}, 'cop 3 txdisable',
                        lambda _s: self._assert_dn_blocked_then_txenable()))))

    def _assert_dn_blocked_then_txenable(self):
        # Fence autopatchdn with cop 2 (RPTENA) so cmdAction guarantees the
        # blocked autopatchdn finished before checking log absence.
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 autopatchdn', lambda _o:
            self.send_rpt_cmd('rpt cmd 456 cop 2', lambda _o2:
                self.wait_for_link_text(
                    'T 456 ARB_ALPHA,RPTENA', 'cop 2 txenable',
                    lambda _m: self.expect_log_absent(
                        '@@@@ Autopatch down', 'txdisable blocks autopatchdn',
                        lambda: (LOGGER.info('txdisable blocked autopatchdn'),
                                 self._step_dn_after_txenable()),
                        start_offset=offset, delay=0),
                    start_offset=offset)))

    def _step_dn_after_txenable(self):
        self.send_rpt_cmd('rpt cmd 456 autopatchdn', lambda _o2:
            self.wait_for_vars(
                '456', {'RPT_AUTOPATCHUP': '0'},
                'autopatchdn after txenable',
                lambda _v: (LOGGER.info('All autopatch checks passed'),
                            self.pass_test())))
