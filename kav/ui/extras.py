"""Menu entries for the dashboard, the connected apps (MCP) and updates."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import webbrowser

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QInputDialog, QLineEdit, QMessageBox

from .. import updater
from ..mcp_client import McpError
from ..services import KNOWN

log = logging.getLogger(__name__)


class Extras(QObject):
    ui = Signal(object)                    # run this function on the UI thread

    def __init__(self, nice, orch, bus, cfg, settings, quit_app, tr: bool):
        super().__init__()
        self.orch, self.bus, self.cfg, self.settings, self.quit_app = orch, bus, cfg, settings, quit_app
        self.L = L = (lambda t, e: t) if tr else (lambda t, e: e)
        self.tr, self.dash, self.found, self.busy = tr, None, None, False
        self.ui.connect(lambda fn: fn())
        self.dash_action = QAction(L("Kontrol paneli", "Dashboard"), self, triggered=self.open_dashboard)
        nice.item(self.dash_action, "", "", L("Ne yaptı, ne kadar harcadı, nerede hata verdi",
                                            "What it did, what it cost, what went wrong"))
        self.apps = nice.submenu(L("Bağlı uygulamalar", "Connected apps"), "", L(
            "Notion, Linear, GitHub… Kav bunları senin girişinle kullanır; bir şeyi değiştirmeden önce sorar",
            "Notion, Linear, GitHub… Kav uses them with your sign-in and asks before changing anything"))
        self.apps.aboutToShow.connect(self.fill_apps)
        self.fill_apps()
        self.update_action = QAction(L("Güncellemeleri denetle", "Check for updates"), self,
                                     triggered=lambda: self.update_clicked())
        nice.item(self.update_action, "")
        if (cfg.get("updates") or {}).get("check", True):
            self.timer = QTimer(self, interval=3_600_000)
            self.timer.timeout.connect(self.daily)
            self.timer.start()
            QTimer.singleShot(60_000, self, self.daily)

    # ---- dashboard
    def open_dashboard(self):
        if self.dash is None:
            from .dashboard import Dashboard
            self.dash = Dashboard(self.cfg.assistant_name, self.tr)
        self.dash.show()
        self.dash.setWindowState(self.dash.windowState() & ~Qt.WindowMinimized)
        self.dash.raise_()
        self.dash.activateWindow()

    # ---- connected apps
    def fill_apps(self):
        L, menu = self.L, self.apps
        for a in menu.actions():
            menu.removeAction(a)
            a.deleteLater()
        have = getattr(self.orch, "services", None)
        mine = dict(have.all) if have else {}

        def entry(text, fn, tip="", enabled=True):
            a = QAction(text, menu, triggered=lambda _=False: fn())
            a.setEnabled(enabled and not self.busy)
            a.setToolTip(tip)
            menu.addAction(a)
        for name, svc in mine.items():
            state = L("yeniden giriş gerekli", "sign in again") if svc.error == "sign-in needed" else svc.error or \
                L("bağlı", "connected")
            entry(f"{name}: {state[:40]}", lambda s=svc: self.manage(s))
        if mine:
            menu.addSeparator()
        taken = {n.lower() for n in mine}
        for name, (url, how) in KNOWN.items():
            if name.lower() not in taken:
                entry(L(f"{name} bağla…", f"Connect {name}…"), lambda n=name, u=url, h=how: self.connect_app(n, u, h))
        entry(L("Başka adres ekle…", "Add another address…"), self.connect_other)
        if have is None:
            entry(L("Kav açılıyor…", "Kav is starting…"), lambda: None, enabled=False)

    def _run(self, make, done):
        """Run a coroutine on the engine's loop; done(error | None) on the UI thread."""
        loop = self.orch.loop
        if loop is None or loop.is_closed() or getattr(self.orch, "services", None) is None:
            self.bus.notify.emit(self.L("Bağlı uygulamalar", "Connected apps"), self.L("Kav henüz açılıyor.", "Kav is still starting."))
            return
        self.busy = True

        async def go():
            try:
                await make()
                err = None
            except McpError as e:
                err = str(e)
            except Exception as e:
                log.exception("connected apps")
                err = type(e).__name__

            def finish():
                self.busy = False
                done(err)
            self.ui.emit(finish)
        asyncio.run_coroutine_threadsafe(go(), loop)

    def _tell(self, text: str):
        self.bus.notify.emit(self.L("Bağlı uygulamalar", "Connected apps"), text)

    def _connect(self, name: str, url: str, token: str = ""):
        L = self.L

        def done(err):
            self._tell(L(f"{name} bağlanamadı: {err}", f"Couldn't connect {name}: {err}") if err else
                       L(f"{name} bağlandı. Artık bana sorabilirsin.", f"{name} is connected. You can ask me about it now."))
        self._run(lambda: self.orch.services.add(name, url, token), done)

    def connect_app(self, name: str, url: str, how: str):
        token = ""
        if how == "token":
            token, ok = QInputDialog.getText(None, name, self.L(
                f"{name} erişim anahtarın (ayarlarından kendin oluşturursun; bu bilgisayarda şifreli saklanır):",
                f"Your {name} access token (you make it in its settings; kept encrypted on this PC):"), QLineEdit.Password)
            if not ok or not token.strip():
                return
        self._connect(name, url, token.strip())

    def connect_other(self):
        L = self.L
        title = L("Uygulama ekle", "Add an app")
        url, ok = QInputDialog.getText(None, title, L("MCP adresi (https://…). Sadece güvendiğin bir servisi ekle:",
                                                      "MCP address (https://…). Only add a service you trust:"))
        if not ok or not url.strip():
            return
        name, ok = QInputDialog.getText(None, title, L("Ona ne ad verelim?", "What should it be called?"))
        if ok and name.strip():
            self._connect(name.strip()[:40], url.strip())

    def manage(self, svc):
        L = self.L
        box = QMessageBox(QMessageBox.NoIcon, svc.name, svc.error or L(f"Bağlı. {len(svc.tools)} araç.", f"Connected. {len(svc.tools)} tools.")
                          if svc.tools or svc.error else L("Hazır; ilk kullanımda bağlanır.", "Ready; it connects when first used."))
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        again = box.addButton(L("Yeniden giriş yap", "Sign in again"), QMessageBox.ActionRole) \
            if "url" in svc.spec and not svc.spec.get("token_env") else None
        gone = box.addButton(L("Bağlantıyı kaldır", "Disconnect"), QMessageBox.DestructiveRole) \
            if svc.name in self.orch.services._saved() else None
        box.addButton(L("Kapat", "Close"), QMessageBox.RejectRole)
        box.exec()
        if again is not None and box.clickedButton() is again:
            async def sign():
                await svc.sign_in()
                await svc.ensure()
            self._run(sign, lambda err: self._tell(f"{svc.name}: {err}" if err else L(f"{svc.name} bağlandı.", f"{svc.name} is connected.")))
        elif gone is not None and box.clickedButton() is gone:
            self._run(lambda: self.orch.services.remove(svc.name), lambda err: self._tell(
                f"{svc.name}: {err}" if err else L(f"{svc.name} kaldırıldı.", f"{svc.name} was disconnected.")))

    # ---- updates
    def daily(self):
        if time.time() - float(self.settings.value("update_checked", 0) or 0) > 86_400:
            self.look(quiet=True)

    def look(self, quiet: bool):
        def work():
            try:
                got, err = updater.check(), ""
            except Exception as e:
                got, err = None, type(e).__name__
            self.ui.emit(lambda: self.looked(got, err, quiet))
        threading.Thread(target=work, daemon=True, name="update-check").start()

    def looked(self, got, err: str, quiet: bool):
        L, title = self.L, self.L("Güncelleme", "Update")
        if not err:
            self.settings.setValue("update_checked", time.time())
        if got:
            self.found = got
            text = L(f"Sürüm {got['version']} hazır…", f"Version {got['version']} is ready…")
            self.update_action.setText(text)
            self.update_action.setProperty("kav_label", text)
            if not quiet or self.settings.value("update_told", "") != got["version"]:
                self.settings.setValue("update_told", got["version"])
                self.bus.notify.emit(title, L(f"Yeni sürüm çıktı: {got['version']}. Menüden kurabilirsin.",
                                              f"A new version is out: {got['version']}. Install it from the menu."))
        elif not quiet:
            self.bus.notify.emit(title, L(f"Denetlenemedi ({err}).", f"Couldn't check ({err}).") if err else
                                 L("En yeni sürümü kullanıyorsun.", "You have the newest version."))

    def update_clicked(self):
        got, L = self.found, self.L
        if not got:
            self.look(quiet=False)
            return
        if not updater.installed() or not got["setup"]:      # a git copy: never touched, the user pulls it
            webbrowser.open(got["page"])
            return
        ask = QMessageBox(QMessageBox.Question, L("Güncelleme", "Update"), L(
            f"Sürüm {got['version']} indirilip kurulsun mu? Kav kapanıp yeniden açılır. Ayarların ve verilerin kalır.",
            f"Download and install version {got['version']}? Kav closes and opens again. Your settings and data stay."),
            QMessageBox.Yes | QMessageBox.No)
        ask.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if ask.exec() != QMessageBox.Yes:
            return
        self.update_action.setEnabled(False)

        def work():
            try:
                updater.start(updater.download(got["setup"]))
                self.ui.emit(self.quit_app)
            except Exception as e:
                log.exception("update failed")
                why = str(e) if isinstance(e, ValueError) else type(e).__name__

                def failed():
                    self.update_action.setEnabled(True)
                    self.bus.notify.emit(L("Güncelleme", "Update"), L(f"Kurulamadı: {why}", f"Couldn't install it: {why}"))
                self.ui.emit(failed)
        threading.Thread(target=work, daemon=True, name="update").start()
