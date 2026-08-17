import Cocoa
import WebKit

@MainActor
final class DraggableWebView: WKWebView {
    override func mouseDown(with event: NSEvent) {
        window?.performDrag(with: event)
    }
}

@MainActor
final class OverlayDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let pageURL: URL
    private var panel: NSPanel?

    init(pageURL: URL) {
        self.pageURL = pageURL
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let size = NSSize(width: 365, height: 165)
        let visible = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let origin = NSPoint(
            x: visible.maxX - size.width - 18,
            y: visible.maxY - size.height - 18
        )
        let panel = NSPanel(
            contentRect: NSRect(origin: origin, size: size),
            styleMask: [.titled, .closable, .nonactivatingPanel, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        panel.delegate = self
        panel.title = "ResolveVote"
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false

        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        let webView = DraggableWebView(
            frame: panel.contentView?.bounds ?? .zero,
            configuration: configuration
        )
        webView.autoresizingMask = [.width, .height]
        webView.setValue(false, forKey: "drawsBackground")
        webView.load(URLRequest(url: pageURL, cachePolicy: .reloadIgnoringLocalCacheData))
        panel.contentView = webView
        panel.orderFrontRegardless()
        self.panel = panel
    }

    func windowWillClose(_ notification: Notification) {
        NSApplication.shared.terminate(nil)
    }
}

guard CommandLine.arguments.count == 2, let pageURL = URL(string: CommandLine.arguments[1]) else {
    FileHandle.standardError.write(Data("usage: overlay_panel.swift URL\n".utf8))
    exit(2)
}

MainActor.assumeIsolated {
    let application = NSApplication.shared
    let delegate = OverlayDelegate(pageURL: pageURL)
    application.setActivationPolicy(.accessory)
    application.delegate = delegate
    application.run()
}
