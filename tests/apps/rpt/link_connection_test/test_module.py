import logging


LOGGER = logging.getLogger(__name__)


def _check_unlinked_variables(test_object, stage):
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
                LOGGER.error(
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
            LOGGER.error(
                "%s: node %s did not report %s= (CLI result %d)",
                stage, node, variable, result,
            )
            return False
    return True


def _check_linked_transcieve_variables(test_object):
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
                LOGGER.error(
                    "during connection: node %s did not report %s=%s "
                    "(CLI result %d)",
                    node, variable, expected_value, result,
                )
                return False
    return True

def __check_linked_receive_variables(test_object):
    asterisk = test_object.ast[0]
    expected_values = {
        "123": {"RPT_LINKS": "1,R456", "RPT_NUMLINKS": "1", "RPT_NUMALINKS": "1", "RPT_ALINKS": "1,456RU"},
        "456": {"RPT_LINKS": "1,T123", "RPT_NUMLINKS": "1", "RPT_NUMALINKS": "1", "RPT_ALINKS": "1,123TU"},
    }
    for node, variables in expected_values.items():
        for variable, expected_value in variables.items():
            result = asterisk.cli_exec_blocking(
                "rpt show variables {}".format(node),
                "{}={}".format(variable, expected_value),
            )
            if result:
                LOGGER.error(
                    "during connection: node %s did not report %s=%s "
                    "(CLI result %d)",
                    node, variable, expected_value, result,
                )
                return False
    return True

def check_before_connection(test_object, triggered_by, source, extra):
    test_object.link_connection_before_ok = _check_unlinked_variables(
        test_object, "before connection"
    )
    return test_object.link_connection_before_ok


def check_connected_transceive_variables(test_object, triggered_by, source, extra):
    test_object.link_connection_during_ok = __check_linked_transcieve_variables(test_object)
    return test_object.link_connection_during_ok

def check_connected_receive_variables(test_object, triggered_by, source, extra):
    test_object.link_connection_during_ok = __check_linked_receive_variables(test_object)
    return test_object.link_connection_during_ok

def check_after_disconnect(test_object, triggered_by, source, extra):
    after_disconnect_ok = _check_unlinked_variables(
        test_object, "after disconnect"
    )
    return (
        test_object.link_connection_before_ok
        and test_object.link_connection_during_ok
        and after_disconnect_ok
    )
