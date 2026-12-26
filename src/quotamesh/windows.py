"""QuotaMesh for Windows: a native window and an icon next to the clock around the dashboard.

Closing the window leaves QuotaMesh running, because connected projects need it. Quit stops it.
The window comes from Windows Forms and the page from Edge WebView2, both through Python.NET. They
are touched on one thread only; everything slow happens on another one.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

import clr

from quotamesh.desktop import STOP_SECONDS, DesktopApp, ShareFiles
from quotamesh.instance import SHOW, handed_over, listen, signal

NAME = "QuotaMesh"
SIZE, SMALLEST = (1180, 800), (720, 520)
# The icon and the WebView2 libraries, which packaging/windows/build.ps1 fetches.
PARTS = Path(getattr(sys, "_MEIPASS", Path(__file__).parents[2] / "build")) / "window"
PAGE, DARK_PAGE = "#f2f3f8", "#0e0f14"  # --page in app.css: no white flash before it loads
GET_WEBVIEW = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"  # Microsoft's own installer
EDITING = {"undo", "redo", "cut", "copy", "paste", "selectAll"}
# Keep a copied key out of the clipboard history and off other devices.
PRIVATE = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)

for assembly in ("System", "System.Drawing", "System.Windows.Forms"):
    clr.AddReference(assembly)
for assembly in ("Core", "WinForms"):
    clr.AddReference(str(PARTS / f"Microsoft.Web.WebView2.{assembly}.dll"))

import Microsoft.Web.WebView2.Core as WebCore
import System
from Microsoft.Web.WebView2.WinForms import WebView2
from Microsoft.Win32 import SystemEvents
from System import Drawing
from System.Threading import ApartmentState, Thread, ThreadStart
from System.Threading.Tasks import Task
from System.Windows import Forms

user32 = ctypes.WinDLL("user32")
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]

# --- Dialogs -------------------------------------------------------------------------------


class Guid(ctypes.Structure):
    _fields_ = [
        ("first", wintypes.DWORD),
        ("second", wintypes.WORD),
        ("third", wintypes.WORD),
        ("rest", ctypes.c_ubyte * 8),
    ]

    def __init__(self, text: str):
        super().__init__()
        ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(self))


def folder_dialog(owner: int, title: str) -> str | None:
    """The folder dialog that Explorer uses. Windows Forms only has the old tree of folders."""
    ole32 = ctypes.oledll.ole32
    dialog, item, name = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()

    pointer = ctypes.POINTER(ctypes.c_void_p)

    def call(target, position: int, *arguments, types=(), result=ctypes.HRESULT):
        """Call a method of a COM object by its place in the interface."""
        table = ctypes.cast(target, ctypes.POINTER(pointer)).contents
        return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *types)(table[position])(
            target, *arguments
        )

    file_open_dialog = Guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")
    interface = Guid("{D57C7288-D4AD-4768-BE02-9D969532D960}")
    ole32.CoCreateInstance(
        ctypes.byref(file_open_dialog), None, 1, ctypes.byref(interface), ctypes.byref(dialog)
    )
    try:
        call(dialog, 9, 0x20 | 0x40, types=[wintypes.DWORD])  # SetOptions: folders, on disk
        call(dialog, 17, title, types=[wintypes.LPCWSTR])  # SetTitle
        try:
            call(dialog, 3, owner, types=[wintypes.HWND])  # Show
        except OSError as exc:
            if exc.winerror & 0xFFFFFFFF == 0x800704C7:  # cancelled
                return None
            raise
        call(dialog, 20, ctypes.byref(item), types=[pointer])  # GetResult
        try:
            types = [ctypes.c_int, pointer]
            call(item, 5, ctypes.c_int(0x80058000), ctypes.byref(name), types=types)  # its path
            path = ctypes.wstring_at(name)
            ctypes.windll.ole32.CoTaskMemFree(name)
            return path
        finally:
            call(item, 2, result=wintypes.ULONG)  # Release
    finally:
        call(dialog, 2, result=wintypes.ULONG)


def dark() -> bool:
    import winreg

    themes = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, themes) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def open_outside(address: str) -> None:
    """Web links belong in the person's own browser."""
    if address.lower().startswith(("https://", "http://")):
        webbrowser.open(address)


class WindowsShell(ShareFiles):
    """The native dialogs and clipboard that ``routes/desktop.py`` offers the window."""

    system = "windows"
    app: WindowsApp

    def choose_folder(self) -> str | None:
        def ask():
            with self.app.front() as owner:
                title = "Choose a folder that holds your projects"
                return folder_dialog(owner.Handle.ToInt64(), title)

        return self.app.on_main(ask)

    def choose_save_file(self, name: str) -> Path | None:
        def ask():
            dialog = Forms.SaveFileDialog()
            shared = name.endswith(".qms")
            dialog.Title = (
                "Save the share file, then send it to your other device"
                if shared
                else "Keep this file somewhere other than this computer"
            )
            dialog.FileName = name
            dialog.Filter = (
                "QuotaMesh share file (*.qms)|*.qms"
                if shared
                else "QuotaMesh recovery file (*.qmr)|*.qmr"
            )
            with self.app.front() as owner:
                chosen = dialog.ShowDialog(owner) == Forms.DialogResult.OK
            return Path(str(dialog.FileName)) if chosen else None

        return self.app.on_main(ask)

    def choose_share_file(self) -> Path | None:
        def ask():
            dialog = Forms.OpenFileDialog()
            dialog.Title = "Choose the share file from your other device"
            dialog.Filter = "QuotaMesh share file (*.qms;*.txt)|*.qms;*.txt|All files (*.*)|*.*"
            with self.app.front() as owner:
                chosen = dialog.ShowDialog(owner) == Forms.DialogResult.OK
            return Path(str(dialog.FileName)) if chosen else None

        return self.app.on_main(ask)

    def copy(self, text: str) -> None:
        def write():
            data = Forms.DataObject()
            data.SetData("UnicodeText", text)
            for name in PRIVATE:
                nothing = System.Array[System.Byte](bytes(4))
                data.SetData(name, System.IO.MemoryStream(nothing))
            Forms.Clipboard.SetDataObject(data, True, 10, 50)

        self.app.on_main(write)

    def send_file(self, path: Path) -> bool:
        """Show the file in its folder, where a right-click offers Share."""
        explorer = Path(os.environ["SYSTEMROOT"]) / "explorer.exe"
        subprocess.Popen(f'"{explorer}" /select,"{path}"')  # Names on Windows have no quotes.
        return True

    def restore(self) -> None:
        self.app.later(self.app.restore)


# --- The app -------------------------------------------------------------------------------


class WindowsApp(DesktopApp):
    def __init__(self, background: bool):
        shell = WindowsShell()
        super().__init__(shell, background)
        shell.app = self
        self.view = self.tray = self.anchor = None
        self.page_ready = self.leaving = False

    def run(self) -> None:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # sharp on every screen
        Forms.Application.EnableVisualStyles()
        Forms.Application.SetCompatibleTextRenderingDefault(False)
        Forms.Application.ThreadException += self.unexpected
        WebCore.CoreWebView2Environment.SetLoaderDllFolderPath(str(PARTS))
        self.anchor = Forms.Control()  # Never seen: other threads reach this one through it.
        self.anchor.Handle  # noqa: B018 - asking for the handle creates it
        if not listen(lambda: self.later(self.opened), lambda: self.later(self.leave)):
            if not self.background:
                signal(SHOW)  # Another start was a moment faster, and may not have been asked.
            return
        if path := handed_over(self.service.data_dir):
            self.open_share(path)
        self.tray = self.make_tray()
        SystemEvents.UserPreferenceChanged += self.colours_changed
        self.in_background(self.start)
        Forms.Application.Run()
        SystemEvents.UserPreferenceChanged -= self.colours_changed

    def unexpected(self, sender, event) -> None:
        if not self.leaving:
            text = (
                f"Quit QuotaMesh and open it again if it misbehaves.\n\n{event.Exception.Message}"
            )
            self.tell("Something went wrong", text)

    def later(self, work: Callable[[], object]) -> None:
        self.anchor.BeginInvoke(System.Action(lambda: work() and None))

    def tell(self, title: str, text: str) -> None:
        self.message(text, title, Forms.MessageBoxButtons.OK, Forms.MessageBoxIcon.Information)

    def message(self, text: str, title: str, buttons, icon):
        with self.front() as owner:
            return Forms.MessageBox.Show(owner, text, title, buttons, icon)

    def ask(self, title: str, text: str) -> bool:
        buttons, icon = Forms.MessageBoxButtons.YesNo, Forms.MessageBoxIcon.Warning
        return self.message(text, title, buttons, icon) == Forms.DialogResult.Yes

    def offer_restore(self, text: str) -> bool:
        question = "Do you want to open your recovery file now?"
        return self.ask("Your keys are locked", f"{text}\n\n{question}")

    def leave(self) -> None:
        if self.leaving:
            return
        self.leaving = True
        self.remember_place()
        if self.window is not None:
            self.window.Hide()
        self.tray.Visible = False

        def stop() -> None:
            self.service.stop()
            # Everything is saved, so nothing that .NET still does may keep QuotaMesh open.
            limit = threading.Timer(STOP_SECONDS, os._exit, [0])
            limit.daemon = True
            limit.start()
            self.later(self.finish)

        self.in_background(stop)

    def finish(self) -> None:
        self.drop_window()
        self.tray.Dispose()
        Forms.Application.ExitThread()

    # --- Window ----------------------------------------------------------------------------

    def visible(self) -> bool:
        return self.window is not None and self.window.Visible

    @contextmanager
    def front(self):
        """What a dialog belongs to, so that it cannot open behind another program's window."""
        if self.visible():
            yield self.window
            return
        stand_in = Forms.Form()
        stand_in.Text, stand_in.Icon = NAME, Drawing.Icon(str(PARTS / "QuotaMesh.ico"))
        stand_in.FormBorderStyle = getattr(Forms.FormBorderStyle, "None")
        stand_in.StartPosition = Forms.FormStartPosition.CenterScreen
        stand_in.Size, stand_in.Opacity = Drawing.Size(1, 1), 0
        stand_in.TopMost = True
        stand_in.Show()
        stand_in.Activate()
        try:
            yield stand_in
        finally:
            stand_in.Dispose()

    def handle(self) -> int:
        return self.window.Handle.ToInt64() if self.visible() else 0

    def show(self) -> None:
        self.background = False
        if not self.service.running or self.leaving:
            return
        if self.window is None:
            self.make_window()
        self.window.Show()
        if self.window.WindowState == Forms.FormWindowState.Minimized:
            user32.ShowWindow(wintypes.HWND(self.handle()), 9)  # back to its earlier size
        self.window.Activate()
        user32.SetForegroundWindow(self.handle())

    def opened(self) -> None:
        """QuotaMesh was opened again, perhaps by double-clicking a share file."""
        path = handed_over(self.service.data_dir)
        if path is None or not self.open_share(path):
            self.show()

    def make_window(self) -> None:
        window = Forms.Form()
        window.Text = NAME
        window.Icon = Drawing.Icon(str(PARTS / "QuotaMesh.ico"))
        scale = window.DeviceDpi / 96
        window.MinimumSize = Drawing.Size(*(int(side * scale) for side in SMALLEST))
        room = Forms.Screen.PrimaryScreen.WorkingArea
        window.Size = Drawing.Size(
            min(int(SIZE[0] * scale), room.Width), min(int(SIZE[1] * scale), room.Height)
        )
        window.StartPosition = Forms.FormStartPosition.CenterScreen
        self.window = window
        self.return_to_place()
        window.FormClosing += self.closing
        window.FormClosed += self.closed
        self.view, self.page_ready = WebView2(), False
        self.view.Dock = Forms.DockStyle.Fill
        self.view.CoreWebView2InitializationCompleted += self.view_ready
        window.Controls.Add(self.view)
        self.colour()
        self.prepare_view()

    def prepare_view(self) -> None:
        """Start the web view, which answers in ``view_ready``."""
        view = self.view
        options = WebCore.CoreWebView2EnvironmentOptions()
        options.IsCustomCrashReportingEnabled = True  # A crash report could contain a shown key.

        def prepared(task) -> None:
            if task.IsFaulted:
                self.later(self.no_view)
            else:
                self.later(lambda: attach(task.Result))

        def attach(environment) -> None:
            if view.IsDisposed:
                return
            private = environment.CreateCoreWebView2ControllerOptions()
            private.IsInPrivateModeEnabled = True  # Nothing about the session is kept on disk.
            view.EnsureCoreWebView2Async(environment, private)

        folder = str(self.service.data_dir / "window")
        started = WebCore.CoreWebView2Environment.CreateAsync(None, folder, options)
        started.ContinueWith(
            System.Action[Task[WebCore.CoreWebView2Environment]](prepared),
        )

    def view_ready(self, sender, event) -> None:
        if not event.IsSuccess:
            self.no_view()
            return
        core = self.view.CoreWebView2
        settings = core.Settings
        settings.AreDevToolsEnabled = False
        settings.AreHostObjectsAllowed = False
        settings.IsWebMessageEnabled = False
        settings.IsStatusBarEnabled = False
        settings.IsSwipeNavigationEnabled = False
        settings.IsGeneralAutofillEnabled = False
        settings.IsPasswordAutosaveEnabled = False
        settings.IsReputationCheckingRequired = False  # It would send addresses to Microsoft.
        core.NavigationStarting += self.navigating
        core.NavigationCompleted += self.navigated
        core.NewWindowRequested += self.opening
        core.ContextMenuRequested += self.right_clicked
        core.ProcessFailed += self.view_failed
        self.reload()

    def no_view(self) -> None:
        self.drop_window()
        text = (
            "The window needs Microsoft Edge WebView2. It is part of Windows, but missing or "
            "damaged on this computer. Your connected projects keep working.\n\n"
            "Do you want to download it from Microsoft now? Open QuotaMesh again afterwards."
        )
        if self.ask("QuotaMesh cannot show its window", text):
            webbrowser.open(GET_WEBVIEW)

    def drop_window(self) -> None:
        window, self.window, self.view, self.page_ready = self.window, None, None, False
        if window is not None:
            window.FormClosing -= self.closing
            window.FormClosed -= self.closed
            window.Dispose()

    def reload(self) -> None:
        if self.view is not None and self.view.CoreWebView2 is not None and self.service.running:
            self.page_ready = False
            self.view.CoreWebView2.Navigate(self.service.link())

    def loading(self) -> bool:
        return not self.page_ready

    def execute(self, script: str) -> None:
        self.view.CoreWebView2.ExecuteScriptAsync(script)

    def navigating(self, sender, event) -> None:
        if not self.ours(str(event.Uri)):
            event.Cancel = True
            open_outside(str(event.Uri))

    def navigated(self, sender, event) -> None:
        if event.IsSuccess:
            self.page_ready = True
            self.loaded()

    def opening(self, sender, event) -> None:
        event.Handled = True
        open_outside(str(event.Uri))

    def right_clicked(self, sender, event) -> None:
        """Offer copy and paste, not the browser's commands."""
        items = event.MenuItems
        for position in reversed(range(items.Count)):
            if str(items[position].Name) not in EDITING:
                items.RemoveAt(position)
        event.Handled = items.Count == 0

    def view_failed(self, sender, event) -> None:
        kinds = WebCore.CoreWebView2ProcessFailedKind
        if event.ProcessFailedKind == kinds.BrowserProcessExited:
            visible = self.visible()
            self.later(self.drop_window)
            if visible:
                self.later(self.show)
        elif event.ProcessFailedKind == kinds.RenderProcessExited:
            self.later(self.reload)

    def closing(self, sender, event) -> None:
        if event.CloseReason == Forms.CloseReason.WindowsShutDown:
            return  # Another program may still stop the shutdown.
        event.Cancel = True
        if event.CloseReason != Forms.CloseReason.UserClosing:
            self.leave()  # Ended from Task Manager.
            return
        self.remember_place()
        self.window.Hide()
        store = self.service.app.state.store if self.service.app else None
        if store is not None and not store.setting("tray_explained"):
            store.set_setting("tray_explained", "1")
            text = (
                "Your connected projects need it. To stop it, right-click this icon "
                "and choose Quit."
            )
            icon = Forms.ToolTipIcon.Info
            self.tray.ShowBalloonTip(8000, "QuotaMesh keeps running", text, icon)

    def closed(self, sender, event) -> None:
        self.service.stop()  # Windows really is shutting down.

    def remember_place(self) -> None:
        if self.window is None or self.service.app is None:
            return
        normal = self.window.WindowState == Forms.FormWindowState.Normal
        place = self.window.Bounds if normal else self.window.RestoreBounds
        full = int(self.window.WindowState == Forms.FormWindowState.Maximized)
        numbers = (place.X, place.Y, place.Width, place.Height, full)
        self.service.app.state.store.set_setting("window", " ".join(map(str, numbers)))

    def return_to_place(self) -> None:
        saved = (self.service.app.state.store.setting("window") or "").split()
        if len(saved) != 5:
            return
        *numbers, full = map(int, saved)
        place = Drawing.Rectangle(*numbers)
        if not any(screen.WorkingArea.IntersectsWith(place) for screen in Forms.Screen.AllScreens):
            return  # That screen is gone.
        self.window.StartPosition = Forms.FormStartPosition.Manual
        self.window.Bounds = place
        if full:
            self.window.WindowState = Forms.FormWindowState.Maximized

    def colours_changed(self, sender, event) -> None:
        self.later(self.colour)

    def colour(self) -> None:
        """Follow the light or dark setting of Windows, as the page itself does."""
        if self.window is None:
            return
        use_dark = ctypes.c_int(dark())
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(self.window.Handle.ToInt64()), 20, ctypes.byref(use_dark), 4
        )
        shade = Drawing.ColorTranslator.FromHtml(DARK_PAGE if use_dark.value else PAGE)
        self.window.BackColor = self.view.DefaultBackgroundColor = shade

    # --- Recovery file ---------------------------------------------------------------------

    def ask_recovery_file(self) -> tuple[Path, str] | None:
        dialog = Forms.OpenFileDialog()
        dialog.Title = "Choose your QuotaMesh recovery file"
        dialog.Filter = "QuotaMesh recovery file (*.qmr)|*.qmr|All files (*.*)|*.*"
        with self.front() as owner:
            if dialog.ShowDialog(owner) != Forms.DialogResult.OK:
                return None
            passphrase = self.ask_passphrase(owner)
        return None if passphrase is None else (Path(str(dialog.FileName)), passphrase)

    def ask_passphrase(self, owner) -> str | None:
        form = Forms.Form()
        form.Text = "Open recovery file"
        form.Font = Drawing.SystemFonts.MessageBoxFont
        form.FormBorderStyle = Forms.FormBorderStyle.FixedDialog
        form.MinimizeBox = form.MaximizeBox = form.ShowInTaskbar = False
        form.StartPosition = Forms.FormStartPosition.CenterScreen
        form.AutoSize, form.AutoSizeMode = True, Forms.AutoSizeMode.GrowAndShrink
        unit = form.Font.Height
        column = Forms.FlowLayoutPanel()
        column.FlowDirection, column.AutoSize = Forms.FlowDirection.TopDown, True
        column.WrapContents, column.Padding = False, Forms.Padding(unit)
        label = Forms.Label()
        label.Text, label.AutoSize = "Type the passphrase you chose when you saved this file.", True
        box = Forms.TextBox()
        box.UseSystemPasswordChar, box.Width = True, unit * 22
        buttons = Forms.FlowLayoutPanel()
        buttons.AutoSize, buttons.Anchor = True, Forms.AnchorStyles.Right
        for text, result in (
            ("Restore", Forms.DialogResult.OK),
            ("Cancel", Forms.DialogResult.Cancel),
        ):
            button = Forms.Button()
            button.Text, button.DialogResult, button.AutoSize = text, result, True
            buttons.Controls.Add(button)
        form.AcceptButton, form.CancelButton = buttons.Controls[0], buttons.Controls[1]
        for part in (label, box, buttons):
            column.Controls.Add(part)
        form.Controls.Add(column)
        accepted = form.ShowDialog(owner) == Forms.DialogResult.OK
        passphrase = str(box.Text)
        form.Dispose()
        return passphrase if accepted else None

    # --- Icon next to the clock ------------------------------------------------------------

    def make_tray(self):
        menu = Forms.ContextMenuStrip()

        def line(title: str, action: Callable[[], object]) -> None:
            handler = System.EventHandler(lambda sender, event: action() and None)
            menu.Items.Add(title, None, handler)

        line(f"Open {NAME}", self.show)
        line("Add Key…", lambda: self.page("QM.addKey()"))
        line("Settings…", lambda: self.page("QM.go('/settings')"))
        menu.Items.Add(Forms.ToolStripSeparator())
        line("Restore Recovery File…", self.restore)
        menu.Items.Add(Forms.ToolStripSeparator())
        line(f"Quit {NAME}", self.leave)
        tray = Forms.NotifyIcon()
        small = Forms.SystemInformation.SmallIconSize
        tray.Icon = Drawing.Icon(str(PARTS / "QuotaMesh.ico"), small)
        tray.Text, tray.ContextMenuStrip, tray.Visible = NAME, menu, True
        tray.MouseClick += self.tray_clicked
        return tray

    def tray_clicked(self, sender, event) -> None:
        if event.Button == Forms.MouseButtons.Left:
            self.show()


def run(background: bool) -> None:
    """Show the app and return when the person quits it."""
    problems: list[BaseException] = []

    def work() -> None:
        try:
            WindowsApp(background).run()
        except BaseException as exc:  # noqa: BLE001 - raised again below, outside .NET
            problems.append(exc)

    window_thread = Thread(ThreadStart(work))
    window_thread.SetApartmentState(ApartmentState.STA)  # Windows dialogs require it.
    window_thread.Start()
    window_thread.Join()
    if problems:
        raise problems[0]
