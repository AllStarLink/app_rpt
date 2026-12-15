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
                "{}=0\n".format(variable),
            )
            if result:
                log(
                    "%s: node %s did not report %s=0 (CLI result %d)",
                    stage, node, variable, result,
                )
                return False
        # Test the ALINKS variable when unlinked. Only ALINKS is not a
        # plain "0" flag: rpt_update_boolean(m..., -1) sets it to "0"
        # when the node thread starts, and rpt_update_links() sets it to
        # an empty value once a link is removed. Both states are valid
        # when unlinked. cli_exec_blocking searches for a substring, so
        # a key of "RPT_ALINKS=" would also match a stale value such as
        # RPT_ALINKS=1,456TU. Match the whole line instead.
        variable = "RPT_ALINKS"
        command = "rpt show variables {}".format(node)
        result = asterisk.cli_exec_blocking(
            command, "{}=\n".format(variable))
        if result:
            result = asterisk.cli_exec_blocking(
                command, "{}=0\n".format(variable))
        if result:
            log(
                "%s: node %s did not report %s= or %s=0 "
                "(CLI result %d)",
                stage, node, variable, variable, result,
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


def _send_rpt_cmd_once(test_object, command):
    asterisk = test_object.ast[0]
    # cli_exec_blocking returns 0 when "is not ready" is in the CLI output,
    # and 2 when the text is not in the output. `rpt cmd` rejects a node
    # whose rpt() thread has not set ready=1 yet. ready is set only after
    # the node variables exist (apps/app_rpt.c, rpt()), so the variables
    # can be right while the node still rejects the command. That gap is
    # the ready flag. Retry only this rejection; never repeat a command
    # the node accepted (no "is not ready" text).
    # Returns "not_ready", "accepted", or "failed".
    result = asterisk.cli_exec_blocking(command, "is not ready")
    if result == 0:
        return "not_ready"
    if result == 2:
        return "accepted"
    LOGGER.error("%s: command failed (CLI result %d)", command, result)
    return "failed"


def _send_rpt_cmd_when_ready(test_object, command, timeout=10):
    deadline = time.time() + timeout
    while True:
        status = _send_rpt_cmd_once(test_object, command)
        if status == "accepted":
            # The next AMI event proves that the command worked.
            return True
        if status == "failed":
            return False
        if time.time() >= deadline:
            LOGGER.error(
                "%s: node rejected the command as not ready for %.1f seconds",
                command, timeout)
            return False
        time.sleep(0.1)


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
        # Node variables exist at this point, but ready may lag them.
        # Retry only the "not ready" rejection (bounded by the timeout).
        command_ok = _send_rpt_cmd_when_ready(
            test_object, "rpt cmd 456 ilink 13 123")
        if not command_ok:
            LOGGER.error("before connection: connect command was rejected")
    # Fail fast. Stop the test here so the result names this stage
    # instead of a 30-second reactor timeout with no later events.
    result = _record_check_result(
        test_object, test_object.link_connection_before_ok and command_ok
    )
    if not result:
        try:
            test_object.stop_reactor()
        except Exception:
            LOGGER.exception("before connection: could not stop the test")
    return result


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
