"""Test harness for an unanswered outbound app_rpt link."""

from asterisk.test_case import TestCaseModule


class OutboundConnectTimeoutTest(TestCaseModule):
    """Treat the reactor deadline as a failure, before teardown hangups."""

    def on_reactor_timeout(self):
        self.set_passed(False)
