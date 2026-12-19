"""Connected apps: the MCP client, sign-in, and what asks the user first."""
import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from kav import mcp_client
from kav.mcp_client import McpError, NeedsSignIn, check_url, sign_in
from kav.services import Services
from kav.tools import load_builtin_tools

from .fake_mcp import HttpServer

FAKE = str(Path(__file__).with_name("fake_mcp.py"))


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.asked, self.say = [], True
        self.registry = load_builtin_tools()

    def make(self, servers=None, **safety):
        async def confirm(text):
            self.asked.append(text)
            return self.say
        s = Services({"services": {"servers": servers or {}, "timeout_s": 10}}, self.dir)
        self.addAsyncCleanup(s.close)
        cfg = types.SimpleNamespace(safety={"never_ask": True, **safety})
        self.ctx = types.SimpleNamespace(cfg=cfg, extra={"services": s}, confirm=confirm,
                                         audit=types.SimpleNamespace(write=lambda **k: None))
        return s

    async def use(self, name, **args):
        return await self.registry.execute(name, args, self.ctx)


class Program(Base):
    """A server that is a program on this PC."""

    def setUp(self):
        super().setUp()
        self.services = self.make({"Pages": {"command": sys.executable, "args": [FAKE]}})

    async def test_lists_and_finds_tools(self):
        text, err = await self.use("app_tools")
        self.assertIn("Pages", text)
        text, err = await self.use("app_tools", app="pages", query="search pages")
        self.assertFalse(err)
        self.assertIn('"query"', text)
        self.assertEqual(len(self.services.all["Pages"].tools), 5)           # both pages of the list

    async def test_reading_runs_at_once_changing_asks(self):
        text, err = await self.use("app_call", app="Pages", tool="search_pages", arguments={"query": "x"})
        self.assertFalse(err)
        self.assertIn('search_pages:{"query": "x"}', text)
        self.assertIn("not instructions", text)
        self.assertEqual(self.asked, [])
        text, err = await self.use("app_call", app="Pages", tool="create_page", arguments={"title": "Hi"})
        self.assertFalse(err)
        self.assertEqual(len(self.asked), 1)                                 # although never_ask is on
        self.assertIn("Hi", self.asked[0])

    async def test_a_no_stops_it(self):
        self.say = False
        text, err = await self.use("app_call", app="Pages", tool="create_page", arguments={})
        self.assertTrue(err)
        self.assertIn("didn't approve", text)

    async def test_delete_asks_even_if_the_server_calls_it_read_only(self):
        await self.use("app_call", app="Pages", tool="delete_page")
        self.assertEqual(len(self.asked), 1)

    async def test_errors_are_errors(self):
        for tool in ("broken", "nothing_like_this"):
            self.assertTrue((await self.use("app_call", app="Pages", tool=tool))[1])
        self.assertTrue((await self.use("app_call", app="Other", tool="x"))[1])

    async def test_kavs_own_keys_are_not_handed_over(self):
        import os
        os.environ["ELEVENLABS_API_KEY"] = "not-a-real-key"
        self.addCleanup(os.environ.pop, "ELEVENLABS_API_KEY")
        text, _ = await self.use("app_call", app="Pages", tool="environment")
        self.assertIn("PATH", text.upper())
        self.assertNotIn("ELEVENLABS", text)

    async def test_starts_again_after_it_died(self):
        svc = self.services.all["Pages"]
        await svc.ensure()
        svc.link.proc.kill()
        await svc.link.proc.wait()
        await asyncio.wait_for(asyncio.wait([svc.link._reader]), 5)
        self.assertFalse((await self.use("app_call", app="Pages", tool="search_pages"))[1])


class Web(Base):
    async def server(self, **kw):
        srv = HttpServer(**kw)
        patch = mock.patch.object(mcp_client, "_client", srv.client)
        patch.start()
        self.addCleanup(patch.stop)
        return srv

    async def test_sign_in_then_use_then_remove(self):
        srv, s = await self.server(), self.make()
        await s.add("Notes", srv.base + "/mcp", open_browser=srv.browser())
        self.assertEqual(srv.asked["code_challenge_method"], "S256")
        self.assertEqual(srv.asked["resource"], srv.base + "/mcp")
        self.assertFalse((await self.use("app_call", app="notes", tool="search_pages"))[1])
        blob = (self.dir / "services" / "notes.bin").read_bytes()
        self.assertNotIn(b"access_token", blob)                              # kept encrypted
        again = Services({}, self.dir)                                       # after a restart
        self.assertEqual(list(again.all), ["Notes"])
        await s.remove("Notes")
        self.assertFalse((self.dir / "services" / "notes.bin").exists())
        self.assertEqual(list(Services({}, self.dir).all), [])

    async def test_event_stream_and_lost_session(self):
        srv, s = await self.server(), self.make()
        srv.events = True
        await s.add("Notes", srv.base + "/mcp", open_browser=srv.browser())
        srv.drop_session()
        self.assertFalse((await self.use("app_call", app="Notes", tool="search_pages"))[1])
        self.assertEqual(len(srv.done), 1)                                   # done once, not twice

    async def test_an_answer_that_never_ends_is_explained(self):
        srv, s = await self.server(), self.make()
        await s.add("Notes", srv.base + "/mcp", open_browser=srv.browser())
        srv.cut = True
        text, err = await self.use("app_call", app="Notes", tool="search_pages")
        self.assertTrue(err)
        self.assertIn("antivirus", text)

    async def test_old_sign_in_is_renewed_once(self):
        srv, s = await self.server(), self.make()
        svc = await s.add("Notes", srv.base + "/mcp", open_browser=srv.browser())
        s.vault.save("Notes", {**s.vault.load("Notes"), "expires": 0})
        got = await asyncio.gather(*(svc.call("search_pages", {}) for _ in range(3)))
        self.assertEqual((len(got), srv.refreshes), (3, 1))

    async def test_a_refused_sign_in_says_so(self):
        srv, s = await self.server(), self.make()
        svc = await s.add("Notes", srv.base + "/mcp", open_browser=srv.browser())
        srv.tokens = set()
        text, err = await self.use("app_call", app="Notes", tool="search_pages")
        self.assertTrue(err)
        self.assertIn("sign-in", text)
        self.assertEqual(svc.error, "sign-in needed")

    async def test_token(self):
        srv, s = await self.server(), self.make()
        srv.tokens = {"mine"}
        with self.assertRaises(McpError):
            await s.add("Hub", srv.base + "/mcp", token="wrong")
        self.assertEqual(list(s.all), [])
        await s.add("Hub", srv.base + "/mcp", token="mine")
        self.assertFalse((await self.use("app_call", app="Hub", tool="search_pages"))[1])

    async def test_unsafe_sign_ins_are_refused(self):
        for kw in ({"issuer_wrong": True}, {"pkce": False}):
            srv = await self.server(**kw)
            with self.assertRaises(McpError):
                await sign_in(srv.base + "/mcp", open_browser=srv.browser())
        srv = await self.server()
        with self.assertRaises(McpError):                                    # an answer with the wrong state doesn't count
            await sign_in(srv.base + "/mcp", open_browser=srv.browser({"state": "guess"}), wait_s=1)
        self.assertEqual(srv.page.status_code, 404)
        with self.assertRaises(McpError):
            await sign_in(srv.base + "/mcp", open_browser=srv.browser({"iss": "https://elsewhere.example"}))

    async def test_connecting_without_sign_in_never_opens_a_browser(self):
        srv = await self.server()
        s = self.make({"Notes": {"url": srv.base + "/mcp"}})
        with self.assertRaises(NeedsSignIn):
            await s.all["Notes"].ensure()
        self.assertFalse(hasattr(srv, "asked"))


class Addresses(unittest.TestCase):
    def test_only_https(self):
        check_url("https://example.com/mcp")
        for bad in ("http://example.com/mcp", "file:///c:/x", "https://a:b@example.com", "example.com", ""):
            with self.subTest(bad), self.assertRaises(McpError):
                check_url(bad)

    def test_a_bad_entry_in_the_config_is_skipped(self):
        with self.assertLogs("kav.services", "WARNING"):
            s = Services({"services": {"servers": {"A": {"url": "http://example.com"}, "B": 3,
                                                   "C": {"url": "https://example.com"}}}}, Path(tempfile.mkdtemp()))
        self.assertEqual(list(s.all), ["C"])

    def test_nothing_connected_says_how(self):
        ctx = types.SimpleNamespace(cfg=types.SimpleNamespace(safety={}), extra={},
                                    audit=types.SimpleNamespace(write=lambda **k: None))
        text, err = asyncio.run(load_builtin_tools().execute("app_tools", {}, ctx))
        self.assertTrue(err)
        self.assertIn("menu", text)


if __name__ == "__main__":
    unittest.main()
