import json
import logging
import os
import socket
import ssl
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from twisted.internet import reactor
from twisted.internet.defer import gatherResults

from asterisk.test_case import TestCaseModule


LOGGER = logging.getLogger(__name__)

EXPECTED_PASSWORDS = {
    "4242": "test-secret",
    "4243": "bad-password",
}
UNRESOLVABLE_HOST = "registrar.invalid"

EXPECTED_STATES = {
    "4242": "Registered",
    "4243": "Failed",
    "4244": "Pending",
}

REGISTRATION_RESPONSE = {
    "ipaddr": "2001:db8::10",
    "port": 4569,
    "refresh": 3600,
    "data": ["successfully registered"],
}

STATUS_CHECK_INTERVAL = 0.25
MAX_STATUS_CHECKS = 12


class RegistrationHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        node = None
        error = None
        try:
            if self.path != "/":
                raise ValueError("Unexpected registration request path")
            if self.headers.get("Content-Type") != "application/json":
                raise ValueError("Unexpected registration content type")
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            nodes = request["data"]["nodes"]
            node, = nodes
            expected_request = {
                "port": 4569,
                "data": {
                    "nodes": {
                        node: {
                            "node": node,
                            "passwd": EXPECTED_PASSWORDS[node],
                            "remote": 0,
                        },
                    },
                },
            }
            if request != expected_request:
                raise ValueError("Unexpected registration request body: %r" % request)
        except Exception as exc:
            error = str(exc)

        if error is not None:
            status, body = 400, {"data": ["invalid registration request"]}
        elif node == "4243":
            status, body = 401, {"data": ["invalid password"]}
        else:
            status, body = 200, REGISTRATION_RESPONSE

        response = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)
        reactor.callFromThread(self.server.test_case.registration_received, node, error)

    def log_message(self, format, *args):
        pass


class IPv6RegistrationServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True
    allow_reuse_address = True


class HttpRegistrationIPv6TestCase(TestCaseModule):
    @staticmethod
    def _is_ipv6_available():
        if not socket.has_ipv6:
            return False
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
                probe.bind(("::1", 0))
            return True
        except OSError:
            return False

    def __init__(self, test_path="", test_config=None):
        if not self._is_ipv6_available():
            raise RuntimeError("IPv6 loopback (::1) is not available on this host")

        self._temporary_directory = tempfile.TemporaryDirectory()
        self._received_nodes = set()
        self._request_error = None
        self._cli_started = False
        self._status_checks = 0
        self._server_thread = None
        self._orig_ld_preload = os.environ.get("LD_PRELOAD")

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
                "/CN=::1",
                "-addext",
                "subjectAltName=IP:::1",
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

        shim_c = os.path.join(self._temporary_directory.name, "curl_noverify.c")
        shim_so = os.path.join(self._temporary_directory.name, "curl_noverify.so")
        with open(shim_c, "w") as f:
            f.write(
                "#define _GNU_SOURCE\n"
                "#include <dlfcn.h>\n"
                "#include <curl/curl.h>\n"
                "CURLcode curl_easy_perform(CURL *curl) {\n"
                "    static CURLcode (*real_perform)(CURL *) = NULL;\n"
                "    if (!real_perform) real_perform = dlsym(RTLD_NEXT, \"curl_easy_perform\");\n"
                "    curl_easy_setopt(curl, CURLOPT_PROXY, \"\");\n"
                "    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 0L);\n"
                "    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 0L);\n"
                "    return real_perform(curl);\n"
                "}\n"
            )

        subprocess.run(
            ["gcc", "-shared", "-fPIC", shim_c, "-o", shim_so, "-lcurl", "-ldl"],
            check=True,
        )

        os.environ["LD_PRELOAD"] = (
            "%s:%s" % (shim_so, self._orig_ld_preload)
            if self._orig_ld_preload
            else shim_so
        )

        self._certificate = certificate
        self._server = IPv6RegistrationServer(("::1", 0), RegistrationHandler)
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
        registrar_port = self._server.server_address[1]
        with open(registrations, "w") as config:
            config.write(
                "[general]\n"
                "register_interval = 1\n"
                "\n"
                "[registrations]\n"
                f"register = 4242:test-secret@[::1]:{registrar_port}\n"
                f"register = 4243:bad-password@[::1]:{registrar_port}\n"
                f"register = 4244:test-secret@{UNRESOLVABLE_HOST}\n"
            )

    def registration_received(self, node, error):
        if error is not None:
            self._request_error = error
        else:
            self._received_nodes.add(node)
        if self._cli_started:
            return
        if self._request_error is None and self._received_nodes != EXPECTED_PASSWORDS.keys():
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
        errors = []
        if self._request_error:
            errors.append(self._request_error)

        lines = [line.strip() for line in output.splitlines() if line.strip()]
        header = ["Host", "Username", "Perceived", "Refresh", "State"]
        expected_total = f"{len(EXPECTED_STATES)} HTTP registrations."
        table_start = next(
            (index for index, line in enumerate(lines) if line.split() == header), -1
        )
        table_end = table_start + len(EXPECTED_STATES) + 1
        if table_start < 0 or table_end >= len(lines) or lines[table_end] != expected_total:
            errors.append(f"Expected three rows and footer {expected_total!r}")
        else:
            rows = {}
            expected_host = f"[::1]:{self._server.server_address[1]}"
            for line in lines[table_start + 1:table_end]:
                fields = line.split(maxsplit=4)
                if len(fields) != 5 or fields[1] in rows:
                    errors.append(f"Unexpected registration row: {line!r}")
                    continue
                host, node, perceived, refresh, state = fields
                rows[node] = state
                if node == "4242":
                    if (host, perceived, refresh) != (expected_host, "[2001:db8::10]:4569", "3600"):
                        errors.append(f"Unexpected successful IP-literal row: {line!r}")
                elif node == "4243" and (host, perceived) != (expected_host, "<Unregistered>"):
                    errors.append(f"Unexpected failed IP-literal row: {line!r}")
                elif node == "4244" and (host, perceived) != (f"{UNRESOLVABLE_HOST}:443", "<Unregistered>"):
                    errors.append(f"Unexpected unresolved-host row: {line!r}")
            if rows != EXPECTED_STATES:
                errors.append(f"Expected states {EXPECTED_STATES!r}, got {rows!r}")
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
            self.stop_reactor()
        else:
            self._check_registry_function()
        return result

    def _check_registry_function(self):
        queries = {
            "4242": REGISTRATION_RESPONSE["ipaddr"],
            "4243": "",
            "4244": "",
        }
        checks = [
            self.ast[0].cli_exec(f"dialplan eval function RPT_REGISTRY({node})")
            for node in queries
        ]
        gatherResults(checks, consumeErrors=True).addCallbacks(
            self._check_registry_results, self._cli_failed, callbackArgs=(queries,)
        )

    def _check_registry_results(self, results, queries):
        passed = True
        for (node, expected), result in zip(queries.items(), results):
            lines = result.output.splitlines()
            values = [
                line.removeprefix("Result:").strip()
                for line in lines
                if line.startswith("Result:")
            ]
            if "Return Value: Success (0)" not in lines or values != [expected]:
                LOGGER.error("RPT_REGISTRY(%s) expected %r, got:\n%s", node, expected, result.output)
                passed = False
        self.set_passed(passed)
        self.stop_reactor()

    def _cli_failed(self, failure):
        LOGGER.error(
            "Unable to query registration status: %s", failure.getErrorMessage()
        )
        self.set_passed(False)
        self.stop_reactor()
        return None

    def on_reactor_timeout(self):
        LOGGER.error("Timed out checking registration status. Received nodes: %s", self._received_nodes)
        self.set_passed(False)

    def _stop_server(self, result):
        if self._orig_ld_preload is None:
            os.environ.pop("LD_PRELOAD", None)
        else:
            os.environ["LD_PRELOAD"] = self._orig_ld_preload

        self._server.shutdown()
        self._server.server_close()
        self._server_thread.join(timeout=2)
        self._temporary_directory.cleanup()
        return result

