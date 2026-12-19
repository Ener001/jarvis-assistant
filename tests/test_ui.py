"""The dashboard, the command box, the menu entries and picking the right app (nothing is shown on the screen)."""
import datetime as dt
import types
import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QSettings
from PySide6.QtWidgets import QApplication

from kav.tools import desktop
from kav.ui import dashboard

app = QApplication.instance() or QApplication([])


def numbers(n, empty=False):
    days = [{"date": (dt.date(2026, 3, 1) + dt.timedelta(days=i)).isoformat(), "cost": 0 if empty else i * 0.11,
             "requests": i, "actions": 0 if empty else (i * 7) % 23, "failed": 0} for i in range(n)]
    return {"days": days, "tools": [] if empty else [("open_application", 41), ("weather", 12)], "models": [],
            "problems": [] if empty else [{"ts": "2026-03-02T10:00:00", "tool": "click", "error": "x"}],
            **{k: sum(d[k] for d in days) for k in ("cost", "requests", "actions", "failed")}}


class Dashboard(unittest.TestCase):
    def test_draws_every_period_also_empty(self):
        for tr in (True, False):
            d = dashboard.Dashboard("Kav", tr)
            for n in (7, 30, 90):
                for empty in (True, False):
                    with mock.patch.object(dashboard.stats, "load", lambda _n, n=n, e=empty: numbers(n, e)):
                        d.show_days(n)
                    self.assertFalse(d.grab().isNull())
                    self.assertEqual(d.table.rowCount(), n)

    def test_axis_tops_are_round(self):
        for v, top in ((0, 1), (0.03, 0.05), (0.7, 1), (1, 1), (3.2, 5), (7, 10), (12, 20), (99, 100), (101, 200)):
            with self.subTest(v):
                self.assertAlmostEqual(dashboard.nice_top(v), top)


class CommandBox(unittest.TestCase):
    def test_right_click_and_place(self):
        from kav.ui import typebox
        store = QSettings("KavTests", "typebox")
        store.clear()
        self.addCleanup(store.clear)
        with mock.patch.object(typebox, "QSettings", lambda *_a: store):
            box = typebox.TypeBox(types.SimpleNamespace(trigger=lambda *_a: None))
            got = []
            box.menu_requested.connect(got.append)
            box.edit.customContextMenuRequested.emit(QPoint(5, 5))
            self.assertEqual(len(got), 1)
            store.setValue("typebox_pos", "60,70")
            self.assertTrue(typebox.TypeBox(types.SimpleNamespace(trigger=lambda *_a: None))._placed)
            store.setValue("typebox_pos", "90000,90000")                     # that screen is gone
            self.assertFalse(typebox.TypeBox(types.SimpleNamespace(trigger=lambda *_a: None))._placed)


class Apps(unittest.TestCase):
    def test_the_installed_app_wins_over_its_website(self):
        found = [{"Name": "Music", "AppID": "Chrome._crx_abc"}, {"Name": "music", "AppID": "C:\\Music\\Music.exe"},
                 {"Name": "Web", "AppID": "Chrome._crx_def"}]
        with mock.patch.object(desktop, "_get_start_apps", lambda: found):
            names = desktop.apps_by_name()
        self.assertEqual(names["music"]["AppID"], "C:\\Music\\Music.exe")
        self.assertIn("web", names)


class Menu(unittest.TestCase):
    def test_entries(self):
        from kav.events import Bus
        from kav.ui.extras import Extras
        from kav.ui.menu import KavMenu
        told = []
        bus = Bus()
        bus.notify.connect(lambda _t, m: told.append(m))
        store = QSettings("KavTests", "extras")
        store.clear()
        self.addCleanup(store.clear)
        cfg = types.SimpleNamespace(assistant_name="Kav", get=lambda _k: {"check": False})
        orch = types.SimpleNamespace(services=types.SimpleNamespace(all={}), loop=None)
        e = Extras(KavMenu("Kav"), orch, bus, cfg, store, lambda: None, False)
        texts = [a.text() for a in e.apps.actions()]
        self.assertIn("Connect Notion…", texts)
        orch.services.all["Notion"] = types.SimpleNamespace(name="Notion", error="", tools={}, spec={})
        e.fill_apps()
        texts = [a.text() for a in e.apps.actions()]
        self.assertIn("Notion: connected", texts)
        self.assertNotIn("Connect Notion…", texts)
        new = {"version": "9.0.0", "setup": None, "page": "https://example.com"}
        e.looked(new, "", quiet=True)
        e.looked(new, "", quiet=True)
        self.assertEqual(len(told), 1)                                       # each version is announced once
        e.looked(None, "ConnectError", quiet=True)
        self.assertEqual(len(told), 1)


if __name__ == "__main__":
    unittest.main()
