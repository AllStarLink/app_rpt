import json
import logging
import os
import ssl
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from twisted.internet import reactor

from asterisk.test_case import TestCaseModule


LOGGER = logging.getLogger(__name__)

EXPECTED_REQUEST = {
    "port": 4569,
    "data": {
        "nodes": {
            "4242": {
                "node": "4242",
                "passwd": "test-secret",
                "remote": 0,
            },
        },
    },
}

REGISTRATION_RESPONSE = {
    "ipaddr": "192.0.2.10",
    "port": 4569,
    "refresh": 3600,
    "data": "successfully registered",
}

STATUS_CHECK_INTERVAL = 0.25
MAX_STATUS_CHECKS = 12


class RegistrationHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        error = None
        try:
            if self.path != "/":
                raise ValueError("Unexpected registration request path")
            if self.headers.get("Content-Type") != "application/json":
                raise ValueError("Unexpected registration content type")
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if request != EXPECTED_REQUEST:
                raise ValueError("Unexpected registration request body: %r" % request)
        except Exception as exc:
            error = str(exc)

        response = json.dumps(REGISTRATION_RESPONSE).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)
        self.server.test_case.registration_received(error)

    def log_message(self, format, *args):
        pass


class RegistrationServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class HttpRegistrationTestCase(TestCaseModule):
    def __init__(self, test_path="", test_config=None):
        self._temporary_directory = tempfile.TemporaryDirectory()
        self._request_received = False
        self._request_error = None
        self._cli_started = False
        self._status_checks = 0
        self._server_thread = None

        certificate = os.path.join(self._temporary_directory.name, "cert.pem")
        private_key = os.path.join(self._temporary_directory.name, "key.pem")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-keyout",
                private_key,
                "-out",
                certificate,
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-addext",
                "basicConstraints=critical,CA:TRUE",
                "-addext",
                "keyUsage=critical,digitalSignature,keyCertSign,keyEncipherment",
                "-addext",
                "extendedKeyUsage=serverAuth",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        self._certificate = certificate
        self._server = RegistrationServer(("127.0.0.1", 0), RegistrationHandler)
        self._server.test_case = self
        tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls_context.load_cert_chain(certificate, private_key)
        self._server.socket = tls_context.wrap_socket(
            self._server.socket, server_side=True
        )
        self._server_thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._server_thread.start()

        try:
            super().__init__(test_path, test_config)
        except Exception:
            self._stop_server(None)
            raise

        self.register_stop_observer(self._stop_server)

    def create_asterisk(self, *args, **kwargs):
        super().create_asterisk(*args, **kwargs)

        registrations = os.path.join(
            self.ast[0].astetcdir, "rpt_http_registrations.conf"
        )
        with open(registrations, "w") as config:
            config.write(
                "[general]\n"
                "register_interval = 3600\n"
                "ca_file = %s\n"
                "\n"
                "[registrations]\n"
                "register = 4242:test-secret@127.0.0.1:%d\n"
                % (self._certificate, self._server.server_address[1])
            )

    def registration_received(self, error):
        self._request_error = error
        self._request_received = True
        reactor.callFromThread(self._check_registration)

    def _check_registration(self):
        if not self._request_received or self._cli_started:
            return

        self._cli_started = True
        reactor.callLater(0.1, self._check_cli_status)

    def _check_cli_status(self):
        self._status_checks += 1
        self.ast[0].cli_exec("rpt show registrations").addCallbacks(
            self._check_cli_output, self._cli_failed
        )

    def _check_cli_output(self, result):
        output = result.output
        expected_status = (
            "4242",
            "192.0.2.10:4569",
            "3600",
            "Registered",
            "1 HTTP registration",
        )
        errors = []
        if self._request_error:
            errors.append(self._request_error)
        errors.extend(item for item in expected_status if item not in output)
        if (
            errors
            and not self._request_error
            and self._status_checks < MAX_STATUS_CHECKS
        ):
            reactor.callLater(STATUS_CHECK_INTERVAL, self._check_cli_status)
            return result

        if errors:
            LOGGER.error(
                "Registration test failed: %s\nCLI output:\n%s",
                "; ".join(errors),
                output,
            )
            self.set_passed(False)
        else:
            self.set_passed(True)
        self.stop_reactor()
        return result

    def _cli_failed(self, failure):
        LOGGER.error(
            "Unable to query registration status: %s", failure.getErrorMessage()
        )
        self.set_passed(False)
        self.stop_reactor()
        return None

    def on_reactor_timeout(self):
        LOGGER.error("Timed out waiting for the local registrar request")
        self.set_passed(False)

    def _stop_server(self, result):
        self._server.shutdown()
        self._server.server_close()
        self._server_thread.join(timeout=2)
        self._temporary_directory.cleanup()
        return result
