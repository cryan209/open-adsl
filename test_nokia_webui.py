"""Loopback relay and optional boot-to-browser checks for Nokia R04."""
from concurrent.futures import Future
import http.client
from importlib.util import find_spec
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest

from tools.nokia.webui import DEMO_OUTAGE, LineStopped, LivePeer, WebServer, boot_peer, boot_router, run_live

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")
DSL_PAGE = "/cgi_u/show?_0000_00_h3=DSL+statistics&_2003_01_sh=dsl"


class BrowserTests:
    def serve(self, peer):
        server = WebServer(0, peer)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def request(self, path, headers=None, method="GET", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            reply = conn.getresponse()
            return reply.status, reply.headers, reply.read()
        finally:
            conn.close()


class RelayTests(BrowserTests, unittest.TestCase):
    def test_live_peer_keeps_pending_request_across_nonblocking_steps(self):
        peer = LivePeer(SimpleNamespace(host_link=SimpleNamespace(ethernet=None)))
        peer.step(wait=False)  # Recovery does not wait for the browser.

        def exchange():
            yield
            return b"native response"

        reply = Future()
        peer.jobs.put((exchange(), reply))
        peer.step()
        self.assertFalse(reply.done())
        peer.step(wait=False)
        self.assertEqual(reply.result(), b"native response")
        peer.close()
        with self.assertRaises(LineStopped):
            peer.step(wait=False)
        peer.finish()

    def test_loopback_policy_and_http_headers(self):
        calls = []

        class Peer:
            def exchange(self, request):
                calls.append(request)
                return (b"HTTP/1.0 302 Found\r\nLocation: http://192.0.2.1/cgi/login\r\n"
                        b"Set-Cookie: A=1\r\nSet-Cookie: B=2\r\nContent-Length: 2\r\n\r\nOK")

        self.serve(Peer())
        for headers in ({"Host": "example.org"}, {"Origin": "http://example.org"},
                        {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.request("/", headers)[0], 403)
        self.assertEqual(calls, [])
        status, headers, data = self.request("/apply", {"Cookie": "A=1", "Content-Type": "text/plain"},
                                             method="POST", body=b"example")
        self.assertEqual((status, data), (302, b"OK"))
        self.assertEqual(headers.get_all("Set-Cookie"), ["A=1", "B=2"])
        self.assertEqual(headers["Location"], f"http://127.0.0.1:{self.port}/cgi/login")
        self.assertEqual(calls, [f"POST /apply HTTP/1.0\r\nHost: 127.0.0.1:{self.port}\r\n"
                                 "Cookie: A=1\r\nContent-Type: text/plain\r\nContent-Length: 7\r\n\r\nexample".encode()])


@unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived fixtures and Unicorn")
class NokiaBrowserTests(BrowserTests, unittest.TestCase):
    @staticmethod
    def images():
        root = Path(ROM_DIR)
        return tuple((root / name).read_bytes() for name in ("Gx1x2230.R04", "1-Bxxxx110.R01"))

    def login(self):
        status, headers, page = self.request("/")
        self.assertEqual((status, headers["Server"]), (200, "EksosM/0.1"))
        self.assertIn(b"/cgi_u/main", page)
        session = {"Cookie": headers["Set-Cookie"].split(";", 1)[0]}
        status, headers, _ = self.request("/cgi_u/main", session)
        self.assertEqual(status, 302)
        login = headers["Location"]
        self.assertEqual(login, "/cgi/login?uri=/cgi_u/main")
        status, headers, _ = self.request(login, session)
        self.assertEqual(status, 401)
        self.assertTrue(headers["WWW-Authenticate"].startswith("Basic "))
        status, headers, _ = self.request(login, dict(session, Authorization="Basic YWRtaW46"))  # admin:
        self.assertEqual((status, headers["Location"]), (302, "/cgi_u/main"))
        if headers["Set-Cookie"]:
            session["Cookie"] = headers["Set-Cookie"].split(";", 1)[0]
        return session

    def dsl(self, session):
        status, _, page = self.request(DSL_PAGE, session)
        self.assertEqual(status, 200)
        self.assertIn(b"DSL statistics", page)
        return page

    def test_native_ui(self):
        self.serve(boot_peer(*self.images()))
        session = self.login()
        status, _, page = self.request("/cgi_u/main", session)
        self.assertEqual(status, 200)
        self.assertIn(b"Gx1x2230.R04", page)
        self.assertIn(b"/cgi_u/statistics", page)
        status, headers, gif = self.request("/logo.gif", session)
        self.assertEqual((status, headers["Content-Type"], len(gif), gif[:6]), (200, "image/gif", 1291, b"GIF89a"))
        self.assertRegex(self.dsl(session), rb"activity-status +IDLE")

    def serve_live(self, *, outage=()):
        host = boot_router(*self.images())
        peer = LivePeer(host.modem)
        self.serve(peer)
        ready, outcome = Event(), Future()

        def drive():
            try:
                outcome.set_result(run_live(host, peer, ready.set, outage=outage))
            except Exception as exc:
                outcome.set_exception(exc)
            finally:
                ready.set()

        line = Thread(target=drive, daemon=True)
        line.start()

        def stop():
            peer.close()
            line.join(10)
            self.assertFalse(line.is_alive())
            outcome.result()

        self.addCleanup(stop)
        self.assertTrue(ready.wait(360), "the native line did not become ready")
        if outcome.done():
            outcome.result()
            self.fail("the line stopped before the browser connected")
        return host

    @unittest.skipUnless(os.environ.get("NOKIA_WEBUI_LIVE") == "1", "set NOKIA_WEBUI_LIVE=1 for G.dmt training")
    def test_trained_ui_through_driver(self):
        host = self.serve_live()
        session = self.login()
        status, _, page = self.request("/cgi_u/main", session)
        self.assertEqual(status, 200)
        self.assertIn(b"upstream 512, downstream 7616 kbit/s", page)
        commands = len(host.modem.host_link.commands)
        page = self.dsl(session)
        self.assertRegex(page, rb"activity-status +OPER / FULL")
        self.assertRegex(page, rb"actual-bitrate +7616 kbits +512 kbits")
        self.assertGreater(len(host.modem.host_link.commands), commands)

    @unittest.skipUnless(os.environ.get("NOKIA_WEBUI_RETRAIN") == "1", "set NOKIA_WEBUI_RETRAIN=1 for two training epochs")
    def test_native_ui_survives_retrain(self):
        host = self.serve_live(outage=DEMO_OUTAGE)
        modem, link = host.modem, host.modem.host_link
        original_arm = modem.cpu
        session = self.login()
        self.assertRegex(self.dsl(session), rb"activity-status +OPER / FULL")

        deadline = monotonic() + 360
        # The scripted outage reaches native reset without further requests.
        while not link.resets and monotonic() < deadline:
            sleep(0.25)
        self.assertEqual(link.resets, 1)
        self.assertIn(4, [command for _, command in link.commands])  # SET.CLOSE
        status = None
        while monotonic() < deadline:
            if link.reloads and modem.cpu is not original_arm:
                status, _, page = self.request(DSL_PAGE, session)
                if status == 200 and b"OPER / FULL" in page:
                    self.assertRegex(page, rb"actual-bitrate +7616 kbits +512 kbits")
                    self.assertEqual(link.reloads, 1)
                    return
            sleep(1)
        self.fail(f"native DSL page did not return to OPER: {link.resets=}, {link.reloads=}, {status=}")
