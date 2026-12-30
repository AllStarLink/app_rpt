"""Test COP state-toggle and system-state commands."""

import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rpt_test_common import RptTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class CopTogglesTest(RptTestBase):
    """Verify state-toggle COP commands via ARB_ALPHA and rpt stats."""

    def start(self, ami):
        self.wait_for_ready(('123', '456'), self._connect)

    def _connect(self):
        self.connect_links('456', ((3, '123'),), self._run_toggles)

    def _run_toggles(self):
        # (cop_cmd, expected_arb_alpha or None, expected_stats dict or None)
        checks = [
            ('rpt cmd 456 cop 8', 'TOTDIS', {'Time out timer': 'DISABLED'}),
            ('rpt cmd 456 cop 7', 'TOTENA', {'Time out timer': 'ENABLED'}),
            ('rpt cmd 456 cop 10', 'APDIS', {'Autopatch': 'DISABLED'}),
            ('rpt cmd 456 cop 9', 'APENA', {'Autopatch': 'ENABLED'}),
            ('rpt cmd 456 cop 12', 'LNKDIS', {'User linking commands': 'DISABLED'}),
            ('rpt cmd 456 cop 11', 'LNKENA', {'User linking commands': 'ENABLED'}),
            ('rpt cmd 456 cop 16', 'SKDIS', {'Scheduler': 'DISABLED'}),
            ('rpt cmd 456 cop 15', 'SKENA', {'Scheduler': 'ENABLED'}),
            ('rpt cmd 456 cop 18', 'UFDIS', {'User functions': 'DISABLED'}),
            ('rpt cmd 456 cop 17', 'UFENA', {'User functions': 'ENABLED'}),
            ('rpt cmd 456 cop 19', 'ATENA', {'Tail Time': 'ALTERNATE'}),
            ('rpt cmd 456 cop 20', 'ATDIS', {'Tail Time': 'STANDARD'}),
            ('rpt cmd 456 cop 49', 'NOICE', {'Incoming connections': 'DISABLED'}),
            ('rpt cmd 456 cop 50', 'NOICD', {'Incoming connections': 'ENABLED'}),
            ('rpt cmd 456 cop 13', 'SS0', {'Selected system state': '0'}),
            ('rpt cmd 456 cop 3', None, {'System': 'DISABLED'}),
            ('rpt cmd 456 cop 2', 'RPTENA', {'System': 'ENABLED'}),
        ]

        def _exec(idx):
            if idx >= len(checks):
                self._step_cop14()
                return
            cmd, alpha, stats = checks[idx]
            offset = len(self.read_full_log())

            def _check_stats():
                if stats:
                    self.wait_for_stats(
                        '456', stats, cmd,
                        lambda _s: (LOGGER.info('%s passed', cmd), _exec(idx + 1)))
                else:
                    LOGGER.info('%s passed', cmd)
                    _exec(idx + 1)

            def _after_cmd(_o):
                if alpha:
                    self.wait_for_link_text(
                        'T 456 ARB_ALPHA,%s' % alpha,
                        '%s ARB_ALPHA,%s' % (cmd, alpha),
                        lambda _m: _check_stats(),
                        start_offset=offset)
                else:
                    _check_stats()

            self.send_rpt_cmd(cmd, _after_cmd)

        _exec(0)

    def _step_cop14(self):
        # Change system state to 2 via DTMF (*9142), verify S2 and stats.
        offset = len(self.read_full_log())
        self.send_cli('rpt fun 456 *9142', lambda _o, _r:
            self.wait_for_link_text(
                'T 456 ARB_ALPHA,SS2',
                'cop 14 change state to 2',
                lambda _m: self.wait_for_stats(
                    '456', {'Selected system state': '2'},
                    'cop 14 stats state 2',
                    lambda _s: self._step_cop14_invalid()),
                start_offset=offset))

    def _step_cop14_invalid(self):
        # Non-digit argument to cop 14 must return DC_ERROR (rv=2) without ARB_ALPHA
        # or changing the system state. Wait for the fifth macro digit ('A') to be
        # processed before checking silence (macro_append runs at 100 ms/digit).
        offset = len(self.read_full_log())
        self.send_cli('rpt fun 456 *914A', lambda _o, _r:
            self.wait_for_log(
                r'@@@@ action: cop, param = 14(?:(?!@@@@ action:).)*?collect_function_digits: rv=2\b',
                'cop 14 invalid non-digit returned DC_ERROR',
                lambda _m: self.expect_log_absent(
                    'T 456 ARB_ALPHA,SS',
                    'cop 14 invalid non-digit',
                    lambda: self.wait_for_stats(
                        '456', {'Selected system state': '2'},
                        'cop 14 invalid left state at 2',
                        lambda _s: self._step_sleep_disabled()),
                    start_offset=offset),
                start_offset=offset,
                flags=re.DOTALL))

    def _step_sleep_disabled(self):
        # cop 53/54 are silent no-ops while sleep mode is disabled. Fence with
        # cop 52 (already disabled, unconditionally emits SLPDS) so cmdAction
        # guarantees both 53 and 54 finished before checking log absence.
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 cop 53', lambda _o:
            self.send_rpt_cmd('rpt cmd 456 cop 54', lambda _o2:
                self.send_rpt_cmd('rpt cmd 456 cop 52', lambda _o3:
                    self.wait_for_link_text(
                        'T 456 ARB_ALPHA,SLPDS',
                        'cop 52 fence after sleep-disabled 53/54',
                        lambda _m: self.expect_log_absent(
                            ('T 456 ARB_ALPHA,AWAKE', 'T 456 ARB_ALPHA,SLEEP'),
                            'cop 53/54 while sleep disabled',
                            self._step_sleep_sequence,
                            start_offset=offset, delay=0),
                        start_offset=offset))))

    def _step_sleep_sequence(self):
        # Enable sleep (51), sleep (54), wake (53), disable (52).
        steps = [
            ('rpt cmd 456 cop 51', 'SLPEN'),
            ('rpt cmd 456 cop 54', 'SLEEP'),
            ('rpt cmd 456 cop 53', 'AWAKE'),
            ('rpt cmd 456 cop 52', 'SLPDS'),
        ]

        def _exec(idx):
            if idx >= len(steps):
                LOGGER.info('All cop toggle and system-state checks passed')
                self.pass_test()
                return
            cmd, alpha = steps[idx]
            offset = len(self.read_full_log())
            self.send_rpt_cmd(cmd, lambda _o:
                self.wait_for_link_text(
                    'T 456 ARB_ALPHA,%s' % alpha,
                    '%s ARB_ALPHA,%s' % (cmd, alpha),
                    lambda _m: _exec(idx + 1),
                    start_offset=offset))

        _exec(0)
