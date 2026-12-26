"""Test ilink 9, 10, 17, and 200-215."""

import logging
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ilink_common import IlinkTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class IlinkMiscTest(IlinkTestBase):
    """Exercise ilink 9, 10, 17, and 200-215."""

    def __init__(self, test_path='', test_config=None):
        super().__init__(test_path, test_config)
        self.mdc_events = []

    def start(self, ami):
        ami.registerEvent('MDC-1200', self._on_mdc)
        self.wait_for_ready(('123', '456'), self._connect)

    def _on_mdc(self, ami, event):
        if event.get('node') == '456':
            self.mdc_events.append(event)

    def _connect(self):
        self.send_rpt_cmd('rpt cmd 456 ilink 3 123', lambda _o:
            self.wait_for_vars(
                '456', {'RPT_ALINKS': '1,123TU'},
                'connect 456->123', lambda _v: self._step_ilink9_private()))

    def _step_ilink9_private(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 9 123,hello', lambda _o:
            self.wait_for_log(
                r'Private Text Message for 123 From 456:\s+hello',
                'ilink 9 private text message',
                lambda _m: self.wait_for_log(
                    r"Received text over link: 'T 456 COMPLETE'",
                    'ilink 9 private COMPLETE',
                    lambda _m2: (LOGGER.info('ilink 9 private text passed'),
                                 self._step_ilink9_broadcast()),
                    start_offset=offset),
                start_offset=offset))

    def _step_ilink9_broadcast(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 9 0,broadcast', lambda _o:
            self.wait_for_log(
                r'Text Message From 456:\s+broadcast',
                'ilink 9 broadcast text message',
                lambda _m: self.wait_for_log(
                    r"Received text over link: 'T 456 COMPLETE'",
                    'ilink 9 broadcast COMPLETE',
                    lambda _m2: (LOGGER.info('ilink 9 broadcast text passed'),
                                 self._step_ilink10()),
                    start_offset=offset),
                start_offset=offset))

    def _step_ilink10(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 10', lambda _o:
            self.wait_for_log(
                r'@@@@ ilink param = 10,',
                'ilink 10 invoked',
                lambda _m: self.call_later(0.4, lambda: self._after_ilink10(offset)),
                start_offset=offset))

    def _after_ilink10(self, offset):
        chunk = self.read_full_log()[offset:]
        if 'T 456 COMPLETE' in chunk:
            self.fail('ilink 10 (unused) unexpectedly sent COMPLETE')
            return
        self.get_rpt_vars('456', lambda v: (
            self.fail('ilink 10 broke link: %r' % v)
            if v.get('RPT_ALINKS') != '1,123TU'
            else (LOGGER.info('ilink 10 unused no-op passed'),
                  self._step_ilink17())))

    def _step_ilink17(self):
        self.send_rpt_cmd('rpt cmd 456 ilink 17', lambda _o:
            self._wait_for_mdc())

    def _wait_for_mdc(self, remaining=50):
        if self._stopping:
            return
        if any(ev.get('eventvalue') == 'ID00D' for ev in self.mdc_events):
            LOGGER.info('ilink 17 MDC-1200 ID00D event passed')
            self._step_ilink200_source_rpt()
            return
        if remaining <= 0:
            self.fail('ilink 17: did not receive MDC-1200 EventValue=ID00D '
                      '(events: %r)' % self.mdc_events)
            return
        self.call_later(0.1, self._wait_for_mdc, remaining - 1)

    def _step_ilink200_source_rpt(self):
        # Via rpt cmd (SOURCE_RPT), ilink 200 must NOT trigger do_dtmf_local.
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 200', lambda _o:
            self.wait_for_log(
                r'@@@@ ilink param = 200,',
                'ilink 200 SOURCE_RPT invoked',
                lambda _m: self.call_later(
                    0.8, lambda: self._after_ilink200_rpt(offset)),
                start_offset=offset))

    def _after_ilink200_rpt(self, offset):
        chunk = self.read_full_log()[offset:]
        if 'dtmf_local_timer' in chunk:
            self.fail('ilink 200 from SOURCE_RPT unexpectedly triggered do_dtmf_local')
            return
        LOGGER.info('ilink 200 from SOURCE_RPT correctly ignored')
        self._step_ilink200_to_215_phone()

    def _step_ilink200_to_215_phone(self):
        self.phone_offset = len(self.read_full_log())
        deferred = self._ami.originate(
            channel='Local/456@phone',
            context='dtmf_sender',
            exten='s',
            priority='1',
            timeout=20,
            nowait=True)
        deferred.addErrback(lambda f: self.fail(
            'Could not originate phone call for ilink 200-215: %s' %
            f.getErrorMessage()))
        self._wait_for_all_200_215(deadline=25.0)

    def _wait_for_all_200_215(self, deadline):
        if self._stopping:
            return
        chunk = self.read_full_log()[self.phone_offset:]
        seen = set(re.findall(r'@@@@ ilink param = (20[0-9]|21[0-5]),', chunk))
        expected = {str(n) for n in range(200, 216)}
        if seen == expected and 'time out dtmf_local_timer=1' in chunk:
            LOGGER.info('All ilink 200-215 phone DTMF codes invoked and timed out '
                        'through do_dtmf_local')
            self.pass_test()
            return
        if deadline <= 0:
            missing = sorted(expected - seen)
            self.fail('ilink 200-215 incomplete: missing=%r dtmf_local_timer=%s' %
                      (missing, 'time out dtmf_local_timer=1' in chunk))
            return
        self.call_later(0.2, self._wait_for_all_200_215, deadline - 0.2)
