// Job Radar desktop widget: a small window that sits on the desktop, behind your other windows, on every Space.
// Built by build_widget.sh with tools that come with macOS. It holds no password or key: you sign in once in the window.
ObjC.import("Cocoa");
ObjC.import("WebKit");
const URL_ = "__URL__";
let win, web, delegate;

ObjC.registerSubclass({
  name: "JobRadarDelegate",
  superclass: "NSObject",
  protocols: ["WKUIDelegate", "NSWindowDelegate"],
  methods: {
    // Links that ask for a new window open in the default browser.
    "webView:createWebViewWithConfiguration:forNavigationAction:windowFeatures:": {
      types: ["id", ["id", "id", "id", "id"]],
      implementation: (view, config, action, features) => {
        const u = action.request.URL, scheme = ObjC.unwrap(u.scheme);
        if (scheme === "https" || scheme === "http") $.NSWorkspace.sharedWorkspace.openURL(u);
        return $();
      },
    },
    "windowWillClose:": { types: ["void", ["id"]], implementation: () => $.NSApplication.sharedApplication.terminate($()) },
  },
});

function run() {
  if (win) return;
  const s = $.NSScreen.mainScreen.visibleFrame, w = 340, h = 440;
  const frame = $.NSMakeRect(s.origin.x + s.size.width - w - 24, s.origin.y + s.size.height - h - 24, w, h);
  const style = $.NSWindowStyleMaskTitled | $.NSWindowStyleMaskClosable | $.NSWindowStyleMaskResizable | $.NSWindowStyleMaskFullSizeContentView;
  win = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(frame, style, $.NSBackingStoreBuffered, false);
  win.title = "Job Radar";
  win.titleVisibility = $.NSWindowTitleHidden;
  win.titlebarAppearsTransparent = true;  // the strip at the top drags the widget
  win.releasedWhenClosed = false;
  win.level = -1;  // below normal windows, above the desktop
  win.collectionBehavior = $.NSWindowCollectionBehaviorCanJoinAllSpaces | $.NSWindowCollectionBehaviorStationary;
  win.minSize = $.NSMakeSize(280, 260);
  delegate = $.JobRadarDelegate.alloc.init;
  win.delegate = delegate;
  web = $.WKWebView.alloc.initWithFrameConfiguration($.NSMakeRect(0, 0, w, h), $.WKWebViewConfiguration.alloc.init);
  web.UIDelegate = delegate;
  web.autoresizingMask = $.NSViewWidthSizable | $.NSViewHeightSizable;
  win.contentView = web;
  win.setFrameAutosaveName("JobRadarWidget");
  web.loadRequest($.NSURLRequest.requestWithURL($.NSURL.URLWithString(URL_)));
  win.makeKeyAndOrderFront($());
}
function reopen() { if (win) win.makeKeyAndOrderFront($()); }
function idle() {  // if the first load failed (no internet yet), try again
  if (web && !web.isLoading && !web.URL.js) web.loadRequest($.NSURLRequest.requestWithURL($.NSURL.URLWithString(URL_)));
  return 60;
}
