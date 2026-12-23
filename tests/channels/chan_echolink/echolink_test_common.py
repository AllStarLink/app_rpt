"""Shared helpers for chan_echolink testsuite tests."""

import os
import socket
import socketserver
import struct
import subprocess
import threading
import time

ASTERISK_IP = "127.0.0.1"
AUDIO_PORT = 19998
CONTROL_PORT = AUDIO_PORT + 1
DIRECTORY_PORT = 5200
TEXT_PREFIX = b"oNDATA"


def make_sdes(callsign, name):
    """Build an RTCP RR+SDES packet announcing an EchoLink station."""
    item = (callsign + " " + name).encode("ascii")
    entries = bytes((2, len(item))) + item + b"\x00\x00"
    sdes_length = 8 + len(entries)
    padding = (-sdes_length) % 4
    header = 0xE1 if padding else 0xC1
    sdes = bytes((header, 202)) + struct.pack("!H", (sdes_length + padding) // 4 - 1)
    sdes += b"\x00\x00\x00\x00" + entries
    if padding:
        sdes += bytes(padding)
        sdes = sdes[:-1] + bytes((padding,))
    return b"\xC0\xC9\x00\x01\x00\x00\x00\x00" + sdes


def make_bye(reason="bye"):
    """Build an RTCP RR+BYE packet for disconnecting an EchoLink station."""
    body = b"\x00\x00\x00\x00"
    reason = reason.encode("ascii")
    if reason:
        body += bytes((len(reason),)) + reason
    padding = (-(4 + len(body))) % 4
    if padding:
        body += bytes(padding - 1) + bytes((padding,))
    header = (3 << 6) | (0x20 if padding else 0) | 1
    rtcp = bytes((header, 203)) + struct.pack("!H", (4 + len(body)) // 4 - 1) + body
    return b"\xC0\xC9\x00\x01\x00\x00\x00\x00" + rtcp


class _DirectoryRequestHandler(socketserver.BaseRequestHandler):
    def handle(self):
        request = self.request.recv(1024)
        if request.startswith(b"F"):
            self.request.sendall(self.server.payload)
            self.server.directory_sent.set()
        else:
            self.request.sendall(b"OK")


class DirectoryServer(socketserver.ThreadingTCPServer):
    """Minimal EchoLink TCP directory server for local tests."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, payload=None, entries=None, host=ASTERISK_IP, port=DIRECTORY_PORT):
        if payload is not None:
            self.payload = payload
        elif entries is not None:
            line_count = entries.count(b"\n")
            self.payload = f"@@@\n{line_count}\n".encode("ascii") + entries + b"+++\n"
        else:
            raise ValueError("DirectoryServer requires either payload or entries")
        super().__init__((host, port), _DirectoryRequestHandler)
        self.directory_sent = threading.Event()
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=2)


class EchoLinkPeer:
    """Simulated EchoLink UDP peer bound to a local loopback address."""

    def __init__(self, address, callsign, name, audio_port=AUDIO_PORT, ctrl_port=CONTROL_PORT):
        self.address = address
        self.callsign = callsign
        self.name = name
        self.audio_port = audio_port
        self.ctrl_port = ctrl_port
        self.audio = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.audio.bind((address, audio_port))
        self.control.bind((address, ctrl_port))

    def _recv_control(self, timeout):
        self.control.settimeout(max(0.01, timeout))
        packet, _ = self.control.recvfrom(2048)
        return packet

    def send_connect_request(self):
        packet = make_sdes(self.callsign, self.name)
        self.control.sendto(packet, (ASTERISK_IP, self.ctrl_port))

    def receive_connect_request(self, expected_callsign=b"N0TEST", timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            packet = self._recv_control(deadline - time.monotonic())
            if len(packet) >= 10 and (packet[0] >> 6) == 3 \
                    and packet[1] == 201 and packet[9] == 202:
                if expected_callsign not in packet:
                    raise AssertionError(
                        "Asterisk connect request did not contain its callsign: %r" % packet)
                return packet
        raise AssertionError("Asterisk did not send an EchoLink connect request")

    def reply_to_connect(self):
        packet = make_sdes(self.callsign, self.name)
        self.control.sendto(packet, (ASTERISK_IP, self.ctrl_port))

    def send_bye(self, reason="bye", repeats=3):
        packet = make_bye(reason)
        for _ in range(repeats):
            self.control.sendto(packet, (ASTERISK_IP, self.ctrl_port))

    def receive_bye(self, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            packet = self._recv_control(deadline - time.monotonic())
            if len(packet) >= 10 and packet[9] == 203:
                return packet
        raise AssertionError("Asterisk did not send an EchoLink disconnect")

    def send_text(self, message):
        packet = TEXT_PREFIX + self.callsign.encode("ascii") + b">" + message + b"\r\n"
        self.audio.sendto(packet, (ASTERISK_IP, self.audio_port))

    def receive_audio_text(self, expected, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.audio.settimeout(max(0.01, deadline - time.monotonic()))
            packet, _ = self.audio.recvfrom(2048)
            if expected in packet:
                return packet
        raise AssertionError("%s did not receive expected EchoLink text: %r" % (self.callsign, expected))

    def assert_no_audio_text(self, unexpected, timeout=0.3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.audio.settimeout(max(0.01, deadline - time.monotonic()))
            try:
                packet, _ = self.audio.recvfrom(2048)
            except socket.timeout:
                return
            if unexpected in packet:
                raise AssertionError("EchoLink text was reflected to its sender")

    def assert_no_audio_packet(self, timeout=0.5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.audio.settimeout(max(0.01, deadline - time.monotonic()))
            try:
                packet, _ = self.audio.recvfrom(2048)
            except socket.timeout:
                return
            raise AssertionError(
                "%s unexpectedly received audio/text packet (%d bytes): %r"
                % (self.callsign, len(packet), packet)
            )

    def drain(self, timeout=0.05, max_duration=None):
        for sock in (self.control, self.audio):
            deadline = None if max_duration is None else time.monotonic() + max_duration
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    sock.settimeout(min(timeout, remaining))
                else:
                    sock.settimeout(timeout)
                try:
                    sock.recvfrom(4096)
                except socket.timeout:
                    break

    def close(self):
        self.audio.close()
        self.control.close()


def wait_for_directory_nodes(ast, nodenums, timeout=15):
    """Poll Asterisk CLI until all expected directory node numbers are loaded in el_db."""
    ast_bin = ast.ast_binary
    ast_conf = os.path.join(ast.base, "etc", "asterisk", "asterisk.conf")
    remaining_nodes = [str(n) for n in nodenums]
    deadline = time.monotonic() + timeout
    last_out = ""
    last_err = ""

    while remaining_nodes and time.monotonic() < deadline:
        node = remaining_nodes[0]
        probe = subprocess.run(
            [ast_bin, "-C", ast_conf, "-rx", f"echolink dbget nodename {node}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        last_out, last_err = probe.stdout, probe.stderr
        if f"{node}|" in probe.stdout:
            remaining_nodes.pop(0)
            continue
        time.sleep(0.05)

    if remaining_nodes:
        raise AssertionError(
            "Directory entries %r did not appear in el_db within %.1fs (stdout=%r, stderr=%r)"
            % (remaining_nodes, timeout, last_out, last_err)
        )
