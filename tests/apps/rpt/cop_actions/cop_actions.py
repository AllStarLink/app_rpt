"""Test COP action, mode, diagnostic, and link-control commands."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rpt_test_common import RptTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class CopActionsTest(RptTestBase):
    """Verify action/mode/diagnostic COP commands (skipping cop 1 reset)."""

    def start(self, ami):
        self.wait_for_ready(('123', '456'), self._connect)

    def _connect(self):
        self.connect_links('456', ((3, '123'),), self._run_sequence)

    def _run_sequence(self):
        # Each entry is (description, cli_cmd, check_kind, expected).
        steps = [
            ('cop 4 test tone on', 'rpt cmd 456 cop 4', 'mode', 'TEST_TONE'),
            ('cop 5 disgorge smoke', 'rpt cmd 456 cop 5', 'absent', 'mode=COMPLETE'),
            ('cop 6 SOURCE_RPT ignored', 'rpt cmd 456 cop 6', 'absent', 'mode=COMPLETE'),
            ('cop 21 parrot on', 'rpt cmd 456 cop 21', 'link_text', 'T 456 COMPLETE'),
            ('cop 23 parrot flush', 'rpt cmd 456 cop 23', 'link_text', 'T 456 COMPLETE'),
            ('cop 22 parrot off', 'rpt cmd 456 cop 22', 'link_text', 'T 456 COMPLETE'),
            ('cop 55 parrot once', 'rpt cmd 456 cop 55', 'absent', 'mode=COMPLETE'),
            ('cop 24 flush telem', 'rpt cmd 456 cop 24', 'link_text', 'T 456 COMPLETE'),
            ('cop 25 keyquery brief', 'rpt cmd 456 cop 25', 'link_text', r'K\? \* 456 0 0'),
            ('cop 26 keyquery full', 'rpt cmd 456 cop 26', 'link_text', r'K\? \* 456 0 0'),
            ('cop 27 DAQ bad argc', 'rpt cmd 456 cop 27', 'absent', 'mode=COMPLETE'),
            ('cop 28 DAQ bad argc', 'rpt cmd 456 cop 28', 'absent', 'mode=COMPLETE'),
            ('cop 30 short arg', 'rpt cmd 456 cop 30', 'absent', 'mode=MEMNOTFOUND'),
            ('cop 31 short arg', 'rpt cmd 456 cop 31', 'absent', 'mode=COMPLETE'),
            ('cop 34 telem disable', 'rpt cmd 456 cop 34', 'mode', 'COMPLETE'),
            ('cop 35 telem normal', 'rpt cmd 456 cop 35', 'link_text', 'T 456 COMPLETE'),
            ('cop 33 telem enable', 'rpt cmd 456 cop 33', 'link_text', 'T 456 COMPLETE'),
            ('cop 36 SOURCE_RPT rejected', 'rpt cmd 456 cop 36', 'absent', 'mode=COMPLETE'),
            ('cop 37 SOURCE_RPT rejected', 'rpt cmd 456 cop 37', 'absent', 'mode=COMPLETE'),
            ('cop 38 SOURCE_RPT rejected', 'rpt cmd 456 cop 38', 'absent', 'mode=COMPLETE'),
            ('cop 39 SOURCE_RPT rejected', 'rpt cmd 456 cop 39', 'absent', 'mode=COMPLETE'),
            ('cop 42 eannmode 1', 'rpt cmd 456 cop 42', 'link_text', 'T 456 COMPLETE'),
            ('cop 43 eannmode 2', 'rpt cmd 456 cop 43', 'link_text', 'T 456 COMPLETE'),
            ('cop 44 eannmode 3', 'rpt cmd 456 cop 44', 'link_text', 'T 456 COMPLETE'),
            ('cop 45 lnkact enable', 'rpt cmd 456 cop 45', 'link_text', 'T 456 ARB_ALPHA,LATENA'),
            ('cop 46 lnkact disable', 'rpt cmd 456 cop 46', 'link_text', 'T 456 ARB_ALPHA,LATDIS'),
            ('cop 47 lnkact kill', 'rpt cmd 456 cop 47', 'absent', 'mode=COMPLETE'),
            ('cop 48 page sequence', 'rpt cmd 456 cop 48,1,2,*,#,A', 'mode', 'PAGE'),
            ('cop 56 rx ctcss enable', 'rpt cmd 456 cop 56', 'link_text', 'T 456 ARB_ALPHA,RXPLENA'),
            ('cop 57 rx ctcss disable', 'rpt cmd 456 cop 57', 'link_text', 'T 456 ARB_ALPHA,RXPLDIS'),
            ('cop 58 tx itxctcss enable', 'rpt cmd 456 cop 58', 'link_text', 'T 456 ARB_ALPHA,TXIPLENA'),
            ('cop 59 tx itxctcss disable', 'rpt cmd 456 cop 59', 'link_text', 'T 456 ARB_ALPHA,TXIPLDIS'),
            ('cop 60 MDC1200 short arg', 'rpt cmd 456 cop 60,C,1234', 'absent', 'mode=MDC1200'),
            ('cop 60 MDC1200 I burst', 'rpt cmd 456 cop 60,I,1234', 'mode', 'MDC1200'),
            ('cop 60 MDC1200 C burst', 'rpt cmd 456 cop 60,C,1234,5678,01', 'mode', 'MDC1200'),
            ('cop 61 GPIO non-USB', 'rpt cmd 456 cop 61,GPIO1=1', 'absent', 'mode=COMPLETE'),
            ('cop 62 GPIO quiet non-USB', 'rpt cmd 456 cop 62,GPIO1=0', 'absent', 'mode=COMPLETE'),
            ('cop 63 APRStt no app_gps', 'rpt cmd 456 cop 63,CALL', 'log', r'app_gps is not loaded'),
            ('cop 64 APRStt quiet no app_gps', 'rpt cmd 456 cop 64,CALL', 'log', r'app_gps is not loaded'),
            ('cop 65 POCSAG non-USB', 'rpt cmd 456 cop 65,1200,1234,ATEST', 'absent', 'mode=COMPLETE'),
        ]

        def _exec(idx):
            if idx >= len(steps):
                self._step_parrot_stats_check()
                return
            label, cmd, kind, expected = steps[idx]
            offset = len(self.read_full_log())

            def _done(*_args):
                LOGGER.info('%s passed', label)
                _exec(idx + 1)

            def _after_cmd(_o):
                if kind == 'mode':
                    self.wait_for_telemetry_mode(
                        expected, label, _done, start_offset=offset)
                elif kind == 'link_text':
                    self.wait_for_link_text(
                        expected, label, _done, start_offset=offset)
                elif kind == 'log':
                    self.wait_for_log(
                        expected, label, _done, start_offset=offset)
                elif kind == 'absent':
                    self.expect_log_absent(
                        expected, label, _done, start_offset=offset, delay=0.2)
                else:
                    self.fail('Unknown check kind %r' % kind)

            self.send_rpt_cmd(cmd, _after_cmd)

        _exec(0)

    def _step_parrot_stats_check(self):
        # Verify cop 21 updates rpt stats Parrot Mode to ENABLED, then cop 22 disables it.
        self.send_rpt_cmd('rpt cmd 456 cop 21', lambda _o:
            self.wait_for_stats(
                '456', {'Parrot Mode': 'ENABLED'}, 'cop 21 parrot enabled',
                lambda _s: self.send_rpt_cmd('rpt cmd 456 cop 22', lambda _o2:
                    self.wait_for_stats(
                        '456', {'Parrot Mode': 'DISABLED'}, 'cop 22 parrot disabled',
                        lambda _s2: self._step_cop32_padtest()))))

    def _step_cop32_padtest(self):
        # Enter padtest and submit digits terminated by '#' -> ARB_ALPHA,12#.
        offset = len(self.read_full_log())
        self.send_cli('rpt fun 456 *93212#', lambda _o, _r:
            self.wait_for_link_text(
                'T 456 ARB_ALPHA,12#',
                'cop 32 padtest ARB_ALPHA,12#',
                lambda _m: (LOGGER.info('cop 32 padtest passed'),
                            self._step_phone_cops()),
                start_offset=offset))

    def _step_phone_cops(self):
        # Exercise cop 36-39 (linkmode with phonelinkdynamic=yes) and cop 6 (COR key)
        # from a SOURCE_PHONE channel (Local/456@phone).
        offset = len(self.read_full_log())
        deferred = self._ami.originate(
            channel='Local/456@phone',
            context='phone_driver',
            exten='s',
            priority='1',
            timeout=20,
            nowait=True)
        deferred.addErrback(lambda f: self.fail(
            'Could not originate phone call for cop 6/36-39: %s' %
            f.getErrorMessage()))

        def _wait_completes():
            if self._stopping:
                return
            chunk = self.read_full_log()[offset:]
            count = chunk.count("Received text over link: 'T 456 COMPLETE'")
            keyed = '456TK' in chunk
            if count >= 4 and keyed:
                LOGGER.info('cop 36-39 (count=%d) and cop 6 (456TK) passed', count)
                self.pass_test()
                return
            self.call_later(0.15, _wait_completes)

        _wait_completes()
