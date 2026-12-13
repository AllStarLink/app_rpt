import logging
import time


LOGGER = logging.getLogger(__name__)


def _check_unlinked_variables_once(test_object, stage, quiet=False):
    log = LOGGER.debug if quiet else LOGGER.error
    asterisk = test_object.ast[0]
    for node in ("123", "456"):
        # Test multiple variables existing and being set to 0.
        for variable in ("RPT_LINKS",
                         "RPT_NUMLINKS",
                         "RPT_NUMALINKS",
                         "RPT_RXKEYED",
                         "RPT_AUTOPATCHUP",
                         "RPT_ETXKEYED",
                         "RPT_TXKEYED"):

            result = asterisk.cli_exec_blocking(
                "rpt show variables {}".format(node),
                "{}=0".format(variable),
            )
            if result:
                log(
                    "%s: node %s did not report %s=0 (CLI result %d)",
                    stage, node, variable, result,
                )
                return False
        # Test empty variable - only ALINKS is expected to be empty when unlinked, so we check that it exists but is empty.
        variable = "RPT_ALINKS"
        result = asterisk.cli_exec_blocking(
            "rpt show variables {}".format(node),
            "{}=".format(variable),
        )
        if result:
            log(
                "%s: node %s did not report %s= (CLI result %d)",
                stage, node, variable, result,
            )
            return False
    return True


def _check_linked_transcieve_variables_once(test_object, quiet=False):
    log = LOGGER.debug if quiet else LOGGER.error
    asterisk = test_object.ast[0]
    expected_values = {
        "123": {"RPT_LINKS": "1,T456", "RPT_NUMLINKS": "1", "RPT_NUMALINKS": "1", "RPT_ALINKS": "1,456TU"},
        "456": {"RPT_LINKS": "1,T123", "RPT_NUMLINKS": "1", "RPT_NUMALINKS": "1", "RPT_ALINKS": "1,123TU"},
    }
    for node, variables in expected_values.items():
        for variable, expected_value in variables.items():
            result = asterisk.cli_exec_blocking(
                "rpt show variables {}".format(node),
                "{}={}".format(variable, expected_value),
            )
            if result:
                log(
                    "during connection: node %s did not report %s=%s "
                    "(CLI result %d)",
                    node, variable, expected_value, result,
                )
                return False
    return True

def _check_linked_receive_variables_once(test_object, quiet=False):
    log = LOGGER.debug if quiet else LOGGER.error
    asterisk = test_object.ast[0]
    expected_values = {
        "123": {"RPT_LINKS": "1,T456", "RPT_NUMLINKS": "1", "RPT_NUMALINKS": "1", "RPT_ALINKS": "1,456TU"},
        "456": {"RPT_LINKS": "1,R123", "RPT_NUMLINKS": "1", "RPT_NUMALINKS": "1", "RPT_ALINKS": "1,123RU"},
    }
    for node, variables in expected_values.items():
        for variable, expected_value in variables.items():
            result = asterisk.cli_exec_blocking(
                "rpt show variables {}".format(node),
                "{}={}".format(variable, expected_value),
            )
            if result:
                log(
                    "during connection: node %s did not report %s=%s "
                    "(CLI result %d)",
                    node, variable, expected_value, result,
                )
                return False
    return True


def _wait_for_check(check, stage, timeout):
    # The AMI event starts this check.
    # Poll only until the node variables match.
    # This replaces fixed dialplan waits.
    # On the normal path the first poll after the event passes.
    deadline = time.time() + timeout
    while True:
        if check():
            return True
        if time.time() >= deadline:
            LOGGER.error("%s: variables did not match within %.1f seconds", stage, timeout)
            return False
        time.sleep(0.1)


def _send_rpt_cmd(test_object, command):
    asterisk = test_object.ast[0]
    # cli_exec_blocking returns 0 when the expected text is present.
    # A rejected command prints "is not ready".
    # An accepted command prints no node error text.
    # The next AMI event proves that the command worked.
    result = asterisk.cli_exec_blocking(command, "is not ready")
    return result != 0


def _record_check_result(test_object, result):
    test_object.link_connection_checks_ok = (
        getattr(test_object, "link_connection_checks_ok", True) and result
    )
    if not test_object.link_connection_checks_ok:
        test_object.set_passed(False)
    return test_object.link_connection_checks_ok


def check_before_connection(test_object, triggered_by, source, extra):
    if getattr(test_object, "link_connection_before_started", False):
        return getattr(test_object, "link_connection_checks_ok", True)
    test_object.link_connection_before_started = True
    test_object.link_connection_checks_ok = True
    test_object.link_connection_before_ok = _wait_for_check(
        lambda: _check_unlinked_variables_once(
            test_object, "before connection", quiet=True),
        "before connection", 10)
    command_ok = False
    if test_object.link_connection_before_ok:
        # Node variables exist at this point.
        # Give the ready flag one short tick to catch up.
        time.sleep(0.1)
        command_ok = _send_rpt_cmd(
            test_object, "rpt cmd 456 ilink 13 123")
        if not command_ok:
            LOGGER.error("before connection: connect command was rejected")
    return _record_check_result(
        test_object, test_object.link_connection_before_ok and command_ok
    )


def check_connected_transcieve_variables(test_object, triggered_by, source, extra):
    if getattr(test_object, "link_connection_transcieve_started", False):
        return getattr(test_object, "link_connection_checks_ok", True)
    test_object.link_connection_transcieve_started = True
    test_object.link_connection_transcieve_ok = _wait_for_check(
        lambda: _check_linked_transcieve_variables_once(
            test_object, quiet=True),
        "transceive connection", 10)
    return _record_check_result(
        test_object, test_object.link_connection_transcieve_ok
    )

def check_connected_receive_variables(test_object, triggered_by, source, extra):
    if getattr(test_object, "link_connection_receive_started", False):
        return getattr(test_object, "link_connection_checks_ok", True)
    test_object.link_connection_receive_started = True
    test_object.link_connection_receive_ok = _wait_for_check(
        lambda: _check_linked_receive_variables_once(
            test_object, quiet=True),
        "receive connection", 10)
    return _record_check_result(
        test_object, test_object.link_connection_receive_ok
    )

def check_after_disconnect(test_object, triggered_by, source, extra):
    if getattr(test_object, "link_connection_after_started", False):
        return getattr(test_object, "link_connection_checks_ok", True)
    # Ignore a stop event that arrives before the earlier stages pass.
    # Node 123 can report no links at startup. That event cannot be a
    # disconnect, because the disconnect command is sent only after the
    # receive-connection check passes. Do not set the started flag here,
    # so the real disconnect event can still run this check.
    if getattr(test_object, "link_connection_receive_ok", None) is not True:
        LOGGER.debug("after disconnect: ignoring early stop event")
        return getattr(test_object, "link_connection_checks_ok", True)
    test_object.link_connection_after_started = True
    # Node 123 is the inbound side. It keeps the dead link in its list
    # for the 10-second DISC_TIME grace period after the peer goes away,
    # and RPT_TXKEYED on node 456 can lag a few seconds past that.
    # Run 5 timed out at 15 seconds on exactly that last variable.
    # This poll bound must stay longer than the grace period plus the
    # TXKEYED lag. It still fits inside reactor-timeout: 30 in the YAML.
    after_disconnect_ok = _wait_for_check(
        lambda: _check_unlinked_variables_once(
            test_object, "after disconnect", quiet=True),
        "after disconnect", 20)
    required_checks = {
        "before connection": getattr(
            test_object, "link_connection_before_ok", None
        ),
        "transceive connection": getattr(
            test_object, "link_connection_transcieve_ok", None
        ),
        "receive connection": getattr(
            test_object, "link_connection_receive_ok", None
        ),
    }
    incomplete_checks = [
        stage for stage, result in required_checks.items() if result is not True
    ]
    if incomplete_checks:
        LOGGER.error(
            "after disconnect: required variable checks missing or failed: %s",
            ", ".join(incomplete_checks),
        )
    result = _record_check_result(
        test_object, after_disconnect_ok and not incomplete_checks
    )
    # The YAML stop_test action stops the test as soon as its event
    # pattern matches, before this callback runs. That would stop the
    # test before the 10-second grace period ends. Stop here instead,
    # after the variables are checked.
    try:
        test_object.stop_reactor()
    except Exception:
        LOGGER.exception("after disconnect: could not stop the test")
    return result
