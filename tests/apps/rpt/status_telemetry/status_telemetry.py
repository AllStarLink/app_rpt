"""Test rpt cmd <node> status 1, 2, 3, 4, 5, 11, 12, and 99."""

import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rpt_test_common import RptTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class StatusTelemetryTest(RptTestBase):
    """Exercise status telemetry commands against a connected link."""

    def start(self, ami):
        self.wait_for_ready(('123', '456'), self._connect)

    def _connect(self):
        self.connect_links('456', ((3, '123'),), self._step_status1)

    def _expect_local_only(self, label, cmd, mode, forbidden_prefix, next_fn):
        offset = len(self.read_full_log())
        self.send_rpt_cmd(cmd, lambda _o:
            self.wait_for_telemetry_mode(
                mode, label + ' entered mode=' + mode,
                lambda _m: self.expect_log_absent(
                    forbidden_prefix, label,
                    lambda: (LOGGER.info('%s passed (mode=%s, no %r frame)',
                                         label, mode, forbidden_prefix),
                             next_fn()),
                    start_offset=offset),
                start_offset=offset))

    def _step_status1(self):
        # status 1 triggers ID1 (no T <node> link frame).
        self._expect_local_only(
            'status 1 (ID1)', 'rpt cmd 456 status 1', 'ID1',
            "Received text over link: 'T 456 ID", self._step_status2)

    def _step_status2(self):
        offset = len(self.read_full_log())
        now = int(time.time())

        def _check_time(match):
            epoch = int(match.group(1))
            if abs(epoch - now) > 60:
                self.fail('status 2 epoch %d too far from now %d' %
                          (epoch, now))
                return
            LOGGER.info('status 2 passed: STATS_TIME,%d', epoch)
            self._step_status3()

        self.send_rpt_cmd('rpt cmd 456 status 2', lambda _o:
            self.wait_for_link_text(
                r'T 456 STATS_TIME,(\d+)',
                'status 2 STATS_TIME',
                _check_time,
                start_offset=offset))

    def _step_status3(self):
        offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 status 3', lambda _o:
            self.wait_for_link_text(
                r'T 456 STATS_VERSION,(\d+\.\d+)',
                'status 3 STATS_VERSION',
                lambda m: (LOGGER.info('status 3 passed: STATS_VERSION,%s',
                                       m.group(1)),
                           self._step_status4()),
                start_offset=offset))

    def _step_status4(self):
        # Without app_gps/GPS_READ, STATS_GPS enters telemetry but sends no link frame.
        self._expect_local_only(
            'status 4 (STATS_GPS without GPS_READ)', 'rpt cmd 456 status 4',
            'STATS_GPS', "Received text over link: 'T 456 STATS_GPS",
            self._step_status5)

    def _step_status5(self):
        # Without curdtmfuser/lastdtmfuser set, LASTUSER sends no link frame.
        self._expect_local_only(
            'status 5 (LASTUSER with no DTMF user)', 'rpt cmd 456 status 5',
            'LASTUSER', "Received text over link: 'T 456 LASTUSER",
            self._step_status11)

    def _step_status11(self):
        # status 11 triggers local-only ID (distinct from ID1).
        self._expect_local_only(
            'status 11 (local ID)', 'rpt cmd 456 status 11', 'ID',
            "Received text over link: 'T 456 ID", self._step_status12)

    def _step_status12(self):
        # status 12 is local time only: must NOT emit STATS_TIME over the link.
        self._expect_local_only(
            'status 12 (STATS_TIME_LOCAL)', 'rpt cmd 456 status 12',
            'STATS_TIME_LOCAL', "Received text over link: 'T 456 STATS_TIME",
            self._step_status99)

    def _step_status99(self):
        # status 99 is local legacy GPS: must NOT emit STATS_GPS over the link.
        self._expect_local_only(
            'status 99 (STATS_GPS_LEGACY)', 'rpt cmd 456 status 99',
            'STATS_GPS_LEGACY', "Received text over link: 'T 456 STATS_GPS",
            lambda: (LOGGER.info('All status telemetry steps passed'),
                     self.pass_test()))
