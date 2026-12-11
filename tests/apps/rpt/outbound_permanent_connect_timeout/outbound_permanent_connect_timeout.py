"""Test harness for an unanswered permanent outbound app_rpt link."""

from asterisk.test_case import TestCaseModule


class OutboundPermanentConnectTimeoutTest(TestCaseModule):
    """Observe two complete call attempts before stopping Asterisk."""

    def __init__(self, test_path='', test_config=None):
        super().__init__(test_path, test_config)
        self.hangups = set()

    def ami_connect(self, ami):
        ami.registerEvent('Hangup', self.on_hangup)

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
