"""Test ilink 6 (disconnect all) and ilink 16 (restore all)."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ilink_common import IlinkTestBase  # noqa: E402


LOGGER = logging.getLogger(__name__)


def _parse_link_set(value):
    """Turn ``RPT_LINKS`` like ``2,T123,R789`` into ``{'T123', 'R789'}``."""
    if not value or value == '0':
        return set()
    parts = value.split(',')
    return set(parts[1:])


class IlinkDisconnectAllRestoreTest(IlinkTestBase):
    """Verify ilink 6 disconnects/saves all modes and ilink 16 restores them."""

    def start(self, ami):
        self.log_offset = 0
        self.wait_for_ready(('123', '654', '456', '789'), self._connect_all)

    def _connect_all(self):
        # Issue each connect after the prior one is established so cmdAction
        # is never busy on node 456.
        self.send_rpt_cmd('rpt cmd 456 ilink 13 123', lambda _o:
            self.wait_for_lstats(
                '456', lambda l: l.get('123', {}).get('state') == 'ESTABLISHED',
                'connect 456->123',
                lambda _l1: self.send_rpt_cmd('rpt cmd 456 ilink 2 789', lambda _o2:
                    self.wait_for_lstats(
                        '456', lambda l: l.get('789', {}).get('state') == 'ESTABLISHED',
                        'connect 456->789',
                        lambda _l2: self.send_rpt_cmd('rpt cmd 456 ilink 18 654', lambda _o3:
                            self._verify_all_connected('initial connect',
                                                       self._disconnect_all))))))

    def _verify_all_connected(self, label, next_fn):
        def _lstats_ok(links):
            return (
                links.get('123', {}).get('state') == 'ESTABLISHED' and
                links.get('123', {}).get('permanent') is True and
                links.get('789', {}).get('state') == 'ESTABLISHED' and
                links.get('789', {}).get('permanent') is False and
                links.get('654', {}).get('state') == 'ESTABLISHED' and
                links.get('654', {}).get('permanent') is True
            )

        def _check_vars():
            self.wait_for_vars(
                '456', {'RPT_NUMLINKS': '2', 'RPT_NUMALINKS': '2'},
                label + ' vars count',
                lambda actual: (
                    next_fn()
                    if (_parse_link_set(actual.get('RPT_LINKS', '')) == {'T123', 'R789'} and
                        _parse_link_set(actual.get('RPT_ALINKS', '')) == {'123TU', '789RU'})
                    else self.fail(
                        '%s: unexpected link modes RPT_LINKS=%r RPT_ALINKS=%r' %
                        (label, actual.get('RPT_LINKS'), actual.get('RPT_ALINKS')))
                ))

        self.wait_for_lstats('456', _lstats_ok, label + ' lstats 456',
                             lambda _l: _check_vars())

    def _disconnect_all(self):
        self.log_offset = len(self.read_full_log())
        self.send_rpt_cmd('rpt cmd 456 ilink 6', lambda _o:
            self._verify_all_disconnected())

    def _verify_all_disconnected(self):
        self.wait_for_lstats(
            '456', lambda links: len(links) == 0,
            'ilink 6 lstats 456 empty',
            lambda _l: self.wait_for_vars(
                '456', {'RPT_NUMLINKS': '0', 'RPT_ALINKS': '0', 'RPT_LINKS': '0'},
                'ilink 6 vars 456 empty',
                lambda _v: self.wait_for_log(
                    r'Nodes disconnected: ([^\r\n]+)',
                    'ilink 6 savednodes log',
                    self._check_saved_and_restore,
                    start_offset=self.log_offset)))

    def _check_saved_and_restore(self, match):
        saved = set(part.strip() for part in match.group(1).split(',') if part.strip())
        expected = {'XP123', 'MT789', 'LP654'}
        if saved != expected:
            self.fail('ilink 6 savednodes mismatch: got %r, expected %r' %
                      (saved, expected))
            return
        LOGGER.info('ilink 6 savednodes verified: %s', sorted(saved))
        # Ensure peers also dropped before restoring so reconnect tests fresh links.
        self.wait_for_lstats(
            '123', lambda l: '456' not in l, 'peer 123 dropped after ilink 6',
            lambda _l1: self.wait_for_lstats(
                '789', lambda l: '456' not in l, 'peer 789 dropped after ilink 6',
                lambda _l2: self.wait_for_lstats(
                    '654', lambda l: '456' not in l, 'peer 654 dropped after ilink 6',
                    lambda _l3: self.send_rpt_cmd(
                        'rpt cmd 456 ilink 16',
                        lambda _o: self._verify_all_connected(
                            'ilink 16 restore', self.pass_test)),
                    timeout=15.0),
                timeout=15.0),
            timeout=15.0)
