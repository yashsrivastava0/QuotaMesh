"""QuotaMesh.app: a native window, menus and a menu bar icon around the local dashboard.

Closing the window leaves QuotaMesh running, because connected projects need it. Quit stops it.
Cocoa objects are touched on the main thread only; everything slow happens on another one.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import AppKit
import Foundation
import WebKit
from PyObjCTools import AppHelper

from quotamesh.desktop import DesktopApp, ShareFiles

NAME = "QuotaMesh"
SIZE, SMALLEST = (1180, 800), (720, 520)
CONCEALED = "org.nspasteboard.ConcealedType"  # Asks clipboard managers not to keep a copy.
OK = AppKit.NSModalResponseOK
COMMAND = AppKit.NSEventModifierFlagCommand
SHIFT = AppKit.NSEventModifierFlagShift


def bring_forward() -> None:
    AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)


def alert(title: str, text: str, buttons: tuple[str, ...] = ("OK",), field=None) -> int:
    """Show a message and return the position of the pressed button."""
    bring_forward()
    box = AppKit.NSAlert.alloc().init()
    box.setMessageText_(title)
    box.setInformativeText_(text)
    for name in buttons:
        box.addButtonWithTitle_(name)
    if field is not None:
        box.setAccessoryView_(field)
        box.window().setInitialFirstResponder_(field)
    return box.runModal() - AppKit.NSAlertFirstButtonReturn


def open_outside(url) -> None:
    """Web links belong in the person's own browser."""
    if url is not None and str(url.scheme()).lower() in {"http", "https"}:
        AppKit.NSWorkspace.sharedWorkspace().openURL_(url)


class MacShell(ShareFiles):
    """The native dialogs and clipboard that ``routes/desktop.py`` offers the window."""

    system = "mac"
    app: MacApp

    def choose_folder(self) -> str | None:
        def ask():
            bring_forward()
            panel = AppKit.NSOpenPanel.openPanel()
            panel.setCanChooseFiles_(False)
            panel.setCanChooseDirectories_(True)
            panel.setMessage_("Choose a folder that holds your projects.")
            return str(panel.URL().path()) if panel.runModal() == OK else None

        return self.app.on_main(ask)

    def choose_save_file(self, name: str) -> Path | None:
        def ask():
            bring_forward()
            panel = AppKit.NSSavePanel.savePanel()
            panel.setNameFieldStringValue_(name)
            shared = name.endswith(".qms")
            panel.setMessage_(
                "Save the share file first. Then you can send it with AirDrop."
                if shared
                else "Keep this file somewhere other than this computer."
            )
            return Path(str(panel.URL().path())) if panel.runModal() == OK else None

        return self.app.on_main(ask)

    def choose_share_file(self) -> Path | None:
        def ask():
            bring_forward()
            panel = AppKit.NSOpenPanel.openPanel()
            panel.setMessage_("Choose the share file from your other device.")
            return Path(str(panel.URL().path())) if panel.runModal() == OK else None

        return self.app.on_main(ask)

    def copy(self, text: str) -> None:
        def write():
            board = AppKit.NSPasteboard.generalPasteboard()
            board.clearContents()
            board.setString_forType_(text, AppKit.NSPasteboardTypeString)
            board.setString_forType_("", CONCEALED)

        self.app.on_main(write)

    def send_file(self, path: Path) -> bool:
        """Open AirDrop with the file, or show it in Finder on a Mac that has no AirDrop."""

        def send():
            files = [Foundation.NSURL.fileURLWithPath_(str(path))]
            name = AppKit.NSSharingServiceNameSendViaAirDrop
            self.airdrop = AppKit.NSSharingService.sharingServiceNamed_(name)  # Kept while it runs.
            bring_forward()
            if self.airdrop is not None and self.airdrop.canPerformWithItems_(files):
                self.airdrop.performWithItems_(files)
            else:
                AppKit.NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_(files)
            return True

        return self.app.on_main(send)

    def restore(self) -> None:
        self.app.later(self.app.restore)


class Delegate(AppKit.NSObject):
    """Receives what macOS and the web view report, and passes it to :class:`MacApp`."""

    def applicationDidFinishLaunching_(self, notification):
        self.owner.launched()

    def application_openFiles_(self, app, paths):
        """Files double-clicked in Finder. When that opens the app, this comes before launching."""
        opened = any(self.owner.open_share(str(path)) for path in paths)
        app.replyToOpenOrPrint_(
            AppKit.NSApplicationDelegateReplySuccess
            if opened
            else AppKit.NSApplicationDelegateReplyFailure
        )

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
        self.owner.show()
        return True

    def applicationShouldTerminateAfterLastWindowClosed_(self, app):
        return False

    def applicationSupportsSecureRestorableState_(self, app):
        return True

    def applicationShouldTerminate_(self, app):
        return self.owner.quitting()

    def menuAction_(self, sender):
        self.owner.actions[sender.tag()]()

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, decide):
        url = action.request().URL()
        address = str(url.absoluteString()) if url is not None else ""
        ours = self.owner.ours(address)
        if not ours:
            open_outside(url)
        decide(
            WebKit.WKNavigationActionPolicyAllow if ours else WebKit.WKNavigationActionPolicyCancel
        )

    def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
        self, view, configuration, action, features
    ):
        open_outside(action.request().URL())

    def webView_didFinishNavigation_(self, view, navigation):
        self.owner.loaded()

    def webViewWebContentProcessDidTerminate_(self, view):
        self.owner.reload()


class MacApp(DesktopApp):
    def __init__(self, background: bool):
        shell = MacShell()
        super().__init__(shell, background)
        shell.app = self
        self.actions: list[Callable[[], None]] = []
        self.view = self.status = self.activity = None
        self.app = AppKit.NSApplication.sharedApplication()
        self.app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
        self.delegate = Delegate.alloc().init()
        self.delegate.owner = self
        self.app.setDelegate_(self.delegate)

    def run(self) -> None:
        self.app.run()

    # --- Starting and stopping -------------------------------------------------------------

    def launched(self) -> None:
        self.app.setMainMenu_(self.main_menu())
        self.status = self.menu_bar_icon()
        # Without this macOS slows a windowless app down, and connected projects with it.
        self.activity = Foundation.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            Foundation.NSActivityUserInitiatedAllowingIdleSystemSleep, "Answering your projects"
        )
        self.in_background(self.start)

    def later(self, work: Callable[[], object]) -> None:
        AppHelper.callAfter(work)

    def tell(self, title: str, text: str) -> None:
        alert(title, text)

    def offer_restore(self, text: str) -> bool:
        return alert("Your keys are locked", text, ("Restore Recovery File…", "Quit")) == 0

    def leave(self) -> None:
        self.app.terminate_(None)

    def quitting(self) -> int:
        if self.window is not None:
            self.window.orderOut_(None)

        def stop() -> None:
            self.service.stop()
            self.later(lambda: self.app.replyToApplicationShouldTerminate_(True))

        self.in_background(stop)
        return AppKit.NSTerminateLater

    # --- Window ----------------------------------------------------------------------------

    def show(self) -> None:
        self.background = False
        if not self.service.running:
            return
        if self.window is None:
            self.make_window()
            self.reload()
        bring_forward()
        self.window.makeKeyAndOrderFront_(None)

    def make_window(self) -> None:
        frame = Foundation.NSMakeRect(0, 0, *SIZE)
        style = (
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskMiniaturizable
            | AppKit.NSWindowStyleMaskResizable
        )
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame, style, AppKit.NSBackingStoreBuffered, False
        )
        window.setReleasedWhenClosed_(False)
        window.setTitle_(NAME)
        window.setContentMinSize_(Foundation.NSMakeSize(*SMALLEST))
        window.center()
        window.setFrameAutosaveName_("main")
        settings = WebKit.WKWebViewConfiguration.alloc().init()
        # Signed in anew at every start, so nothing about the session is kept on disk.
        settings.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.nonPersistentDataStore())
        view = WebKit.WKWebView.alloc().initWithFrame_configuration_(frame, settings)
        view.setNavigationDelegate_(self.delegate)
        view.setUIDelegate_(self.delegate)
        window.setContentView_(view)
        window.setInitialFirstResponder_(view)
        self.window, self.view = window, view

    def reload(self) -> None:
        if self.view is None or not self.service.running:
            return
        url = Foundation.NSURL.URLWithString_(self.service.link())
        self.view.loadRequest_(Foundation.NSURLRequest.requestWithURL_(url))

    def loading(self) -> bool:
        return self.view.isLoading()

    def execute(self, script: str) -> None:
        self.view.evaluateJavaScript_completionHandler_(script, None)

    # --- Recovery file ---------------------------------------------------------------------

    def ask_recovery_file(self) -> tuple[Path, str] | None:
        bring_forward()
        panel = AppKit.NSOpenPanel.openPanel()
        panel.setMessage_("Choose your QuotaMesh recovery file.")
        if panel.runModal() != OK:
            return None
        path = Path(str(panel.URL().path()))
        field = AppKit.NSSecureTextField.alloc().initWithFrame_(
            Foundation.NSMakeRect(0, 0, 260, 24)
        )
        text = "Type the passphrase you chose when you saved this file."
        if alert("Open recovery file", text, ("Restore", "Cancel"), field) != 0:
            return None
        return path, str(field.stringValue())

    # --- Menus -----------------------------------------------------------------------------

    def item(self, menu, title: str, action, key: str = "", flags: int = COMMAND):
        """Add a line: ``action`` is one of ours, or the name of a standard Cocoa command."""
        ours = callable(action)
        line = menu.addItemWithTitle_action_keyEquivalent_(
            title, "menuAction:" if ours else action, key
        )
        line.setKeyEquivalentModifierMask_(flags)
        if ours:
            line.setTarget_(self.delegate)
            line.setTag_(len(self.actions))
            self.actions.append(action)
        return line

    def main_menu(self):
        bar = AppKit.NSMenu.alloc().init()

        def submenu(title: str):
            holder = bar.addItemWithTitle_action_keyEquivalent_(title, None, "")
            menu = AppKit.NSMenu.alloc().initWithTitle_(title)
            holder.setSubmenu_(menu)
            return menu

        def line(menu):
            menu.addItem_(AppKit.NSMenuItem.separatorItem())

        def go(path: str):
            return lambda: self.page(f"QM.go('{path}')")

        app = submenu(NAME)
        self.item(app, f"About {NAME}", "orderFrontStandardAboutPanel:")
        line(app)
        self.item(app, "Settings…", go("/settings"), ",")
        line(app)
        self.item(app, f"Hide {NAME}", "hide:", "h")
        others = COMMAND | AppKit.NSEventModifierFlagOption
        self.item(app, "Hide Others", "hideOtherApplications:", "h", others)
        self.item(app, "Show All", "unhideAllApplications:")
        line(app)
        self.item(app, f"Quit {NAME}", "terminate:", "q")

        file = submenu("File")
        self.item(file, "Add Key…", lambda: self.page("QM.addKey()"), "n")
        add = "QM.pickFolder(path => QM.addFolders([path]))"
        self.item(file, "Add Folder…", lambda: self.page(add), "o")
        line(file)
        self.item(file, "Save Recovery File…", lambda: self.page("QM.recoveryDialog()"))
        self.item(file, "Restore Recovery File…", self.restore)
        line(file)
        self.item(file, "Close Window", "performClose:", "w")

        edit = submenu("Edit")
        self.item(edit, "Undo", "undo:", "z")
        self.item(edit, "Redo", "redo:", "z", COMMAND | SHIFT)
        line(edit)
        self.item(edit, "Cut", "cut:", "x")
        self.item(edit, "Copy", "copy:", "c")
        self.item(edit, "Paste", "paste:", "v")
        self.item(edit, "Select All", "selectAll:", "a")

        view = submenu("View")
        pages = {"Home": "/", "Keys": "/keys", "Projects": "/projects"}
        for number, (title, path) in enumerate(pages.items(), 1):
            self.item(view, title, go(path), str(number))
        line(view)
        self.item(view, "Reload", self.reload, "r")
        full = COMMAND | AppKit.NSEventModifierFlagControl
        self.item(view, "Enter Full Screen", "toggleFullScreen:", "f", full)

        window = submenu("Window")
        self.item(window, "Minimize", "performMiniaturize:", "m")
        self.item(window, "Zoom", "performZoom:")
        line(window)
        self.item(window, NAME, self.show, "0")
        self.app.setWindowsMenu_(window)
        return bar

    def menu_bar_icon(self):
        icon = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(
            AppKit.NSVariableStatusItemLength
        )
        image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("key.fill", NAME)
        image.setTemplate_(True)
        icon.button().setImage_(image)
        menu = AppKit.NSMenu.alloc().init()
        self.item(menu, f"Open {NAME}", self.show)
        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        self.item(menu, f"Quit {NAME}", "terminate:")
        icon.setMenu_(menu)
        return icon


def main(arguments: list[str] | None = None) -> None:
    """Open the app, or run one of the ordinary commands when one is given."""
    arguments = [a for a in arguments or sys.argv[1:] if not a.startswith("-psn_")]
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if arguments and arguments != ["--background"]:
        from quotamesh.cli import app

        app(arguments, prog_name="quotamesh")
        return
    MacApp(background="--background" in arguments).run()


if __name__ == "__main__":
    main()
