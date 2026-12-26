"""Test ilink 1, 2, 3, 8, 11, 12, 13, 18 and node 0 shorthand."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ilink_common import IlinkTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


class IlinkConnectDisconnectTest(IlinkTestBase):
    """Exercise every single-link connect and disconnect ilink command."""

    def start(self, ami):
        self.wait_for_ready(('123', '456'), self._run_steps)

    def _expect_connected(self, label, mode, permanent, next_fn):
        """Assert node 456 and 123 match the expected link mode & perm state."""
        def _check_456_lstats():
            def _pred(links):
                entry = links.get('123')
                return (entry is not None and
                        entry['state'] == 'ESTABLISHED' and
                        entry['permanent'] is permanent)

            self.wait_for_lstats('456', _pred, label + ' lstats 456',
                                 lambda _l: _check_123_vars())

        def _check_123_vars():
            self.wait_for_vars(
                '123',
                {'RPT_ALINKS': '1,456TU', 'RPT_NUMLINKS': '1'},
                label + ' vars 123',
                lambda _v: next_fn())

        if mode == 'local_monitor':
            # Local monitor links are intentionally omitted from RPT_LINKS/ALINKS.
            self.wait_for_vars(
                '456',
                {'RPT_ALINKS': '0', 'RPT_LINKS': '0', 'RPT_NUMLINKS': '0'},
                label + ' vars 456 (local monitor hidden)',
                lambda _v: _check_456_lstats())
        elif mode == 'monitor':
            self.wait_for_vars(
                '456',
                {'RPT_ALINKS': '1,123RU', 'RPT_LINKS': '1,R123',
                 'RPT_NUMLINKS': '1', 'RPT_NUMALINKS': '1'},
                label + ' vars 456 (monitor)',
                lambda _v: _check_456_lstats())
        elif mode == 'transceive':
            self.wait_for_vars(
                '456',
                {'RPT_ALINKS': '1,123TU', 'RPT_LINKS': '1,T123',
                 'RPT_NUMLINKS': '1', 'RPT_NUMALINKS': '1'},
                label + ' vars 456 (transceive)',
                lambda _v: _check_456_lstats())
        else:
            self.fail('Unknown mode %r' % mode)

    def _expect_disconnected(self, label, next_fn):
        self.wait_for_lstats(
            '456', lambda links: '123' not in links,
            label + ' lstats 456 empty',
            lambda _l: self.wait_for_lstats(
                '123', lambda links: '456' not in links,
                label + ' lstats 123 empty',
                lambda _l2: self.wait_for_vars(
                    '456', {'RPT_ALINKS': '0', 'RPT_LINKS': '0',
                            'RPT_NUMLINKS': '0'},
                    label + ' vars 456 unlinked',
                    lambda _v: next_fn()),
                timeout=15.0))

    def _run_steps(self):
        steps = [
            # (label, command, verify_fn)
            ('ilink 3 transceive temp', 'rpt cmd 456 ilink 3 123',
             lambda nxt: self._expect_connected('ilink 3', 'transceive', False, nxt)),
            ('ilink 1 0 disconnect temp via lastlinknode', 'rpt cmd 456 ilink 1 0',
             lambda nxt: self._expect_disconnected('ilink 1 0', nxt)),

            ('ilink 2 monitor temp', 'rpt cmd 456 ilink 2 123',
             lambda nxt: self._expect_connected('ilink 2', 'monitor', False, nxt)),
            ('ilink 11 disconnect temp', 'rpt cmd 456 ilink 11 123',
             lambda nxt: self._expect_disconnected('ilink 11 (temp)', nxt)),

            ('ilink 8 local monitor temp', 'rpt cmd 456 ilink 8 123',
             lambda nxt: self._expect_connected('ilink 8', 'local_monitor', False, nxt)),
            ('ilink 1 disconnect local monitor temp', 'rpt cmd 456 ilink 1 123',
             lambda nxt: self._expect_disconnected('ilink 1 (local monitor)', nxt)),

            ('ilink 13 transceive perm', 'rpt cmd 456 ilink 13 123',
             lambda nxt: self._expect_connected('ilink 13', 'transceive', True, nxt)),
            ('ilink 1 must refuse perm link', 'rpt cmd 456 ilink 1 123',
             lambda nxt: self.call_later(
                 1.0,
                 lambda: self._expect_connected(
                     'ilink 1 refused perm', 'transceive', True, nxt))),
            ('ilink 11 0 disconnect perm via lastlinknode', 'rpt cmd 456 ilink 11 0',
             lambda nxt: self._expect_disconnected('ilink 11 0 (perm)', nxt)),

            ('ilink 12 monitor perm', 'rpt cmd 456 ilink 12 123',
             lambda nxt: self._expect_connected('ilink 12', 'monitor', True, nxt)),
            ('ilink 11 disconnect monitor perm', 'rpt cmd 456 ilink 11 123',
             lambda nxt: self._expect_disconnected('ilink 11 (monitor perm)', nxt)),

            ('ilink 18 local monitor perm', 'rpt cmd 456 ilink 18 123',
             lambda nxt: self._expect_connected('ilink 18', 'local_monitor', True, nxt)),
            ('ilink 11 disconnect local monitor perm', 'rpt cmd 456 ilink 11 123',
             lambda nxt: self._expect_disconnected('ilink 11 (local monitor perm)', nxt)),
        ]

        def _exec(index):
            if index >= len(steps):
                LOGGER.info('All ilink connect/disconnect steps passed')
                self.pass_test()
                return
            label, cmd, verify = steps[index]
            LOGGER.info('Step %d/%d: %s (%s)', index + 1, len(steps), label, cmd)
            self.send_rpt_cmd(cmd, lambda _out: verify(lambda: _exec(index + 1)))

        _exec(0)
