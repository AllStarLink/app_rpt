"""Test harness for an unanswered outbound app_rpt link."""

import logging

from asterisk.test_case import TestCaseModule
from twisted.internet import reactor


LOGGER = logging.getLogger(__name__)


class OutboundPermanentConnectTimeoutTest(TestCaseModule):
    """Observe distinct IAX2 hangups before stopping Asterisk."""

    def __init__(self, test_path='', test_config=None):
        super().__init__(test_path, test_config)
        self.hangups = set()

    def ami_connect(self, ami):
        ami.registerEvent('Hangup', self.on_hangup)
        self.start_link(ami)

    def start_link(self, ami):
        if self._stopping:
            return
        # rpt cmd explicitly rejects commands before the node is ready.
        # Retry only those rejections; never repeat an accepted command.
        deferred = ami.sendDeferred({
            'action': 'Command', 'command': 'rpt cmd 456 ilink 13 123',
        })
        deferred.addCallbacks(lambda response: self.on_command(ami, response),
                              self.on_command_error)

    def on_command(self, ami, response):
        if self._stopping:
            return
        # Inspect CLI output before the AMI response status: a command
        # rejected by app_rpt may still receive an AMI Success response.
        if response.get('output') in ('Node 456 is not ready.',
                                      'Unknown node number 456.'):
            reactor.callLater(0.1, self.start_link, ami)
            return
        if response.get('response') == 'Success':
            LOGGER.info('Node 456 accepted the link command')
            return
        self.on_command_error(response)

    def on_command_error(self, reason):
        LOGGER.error('Link command failed: %s', reason)
        self.set_passed(False)
        self.stop_reactor()

    def on_hangup(self, ami, event):
        if self._stopping or not event.get('channel', '').startswith('IAX2/'):
            return
        self.hangups.add(event['uniqueid'])
        if len(self.hangups) == 4:
            self.set_passed(True)
            self.stop_reactor()

    def on_reactor_timeout(self):
        """Fail before shutdown-generated hangups can count."""
        self.set_passed(False)
