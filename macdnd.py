"""Drag and drop between Finder and the Phone Copy window (macOS only, through AppKit).

Dropping:   files dragged from Finder onto the window are handed to the app, which copies them to
            the phone. The window reports where the pointer is, so the app can pick a folder.
Dragging:   rows of the phone file list can be dragged out to Finder. The files are "promised":
            Finder only asks for them when they are dropped, and the app copies them from the phone
            at that moment, so dragging never copies anything by itself.

Everything degrades quietly: if AppKit isn't available, `install()` returns None and the rest of
the app works as before.
"""

import os
import threading
import time

try:
    import objc
    from AppKit import (NSApp, NSDragOperationCopy, NSDragOperationNone, NSDraggingItem, NSFilePromiseProvider,
                        NSEvent, NSMakeRect, NSPasteboardTypeFileURL, NSPasteboardURLReadingFileURLsOnlyKey, NSURL,
                        NSWorkspace)
    from Foundation import NSError, NSObject, NSOperationQueue
    AVAILABLE = True
except Exception:          # not on a Mac, or PyObjC is missing
    AVAILABLE = False

def _log(message):
    """Set PHONECOPY_DND_LOG to a file path to see what the drag and drop code does (for troubleshooting)."""
    path = os.environ.get("PHONECOPY_DND_LOG")
    if path:
        try:
            with open(path, "a") as f:
                f.write(f"{time.strftime('%H:%M:%S')}  {message}\n")
        except OSError:
            pass


_HANDLERS = {}             # content view -> DropHandler
_CATEGORY_DONE = False
_KEEP = []                 # recent drag helpers stay alive: Finder may ask for files after the drag ends


# ---------------------------------------------------------------------------------------------
# Receiving files dropped on the window
# ---------------------------------------------------------------------------------------------

class DropHandler:
    """Turns AppKit's drag callbacks into three plain calls on the app: hover, leave, drop."""

    def __init__(self, view, on_hover, on_leave, on_drop):
        self.view, self.on_hover, self.on_leave, self.on_drop = view, on_hover, on_leave, on_drop

    @staticmethod
    def paths(sender):
        pb = sender.draggingPasteboard()
        urls = pb.readObjectsForClasses_options_([NSURL], {NSPasteboardURLReadingFileURLsOnlyKey: True}) or []
        return [str(u.path()) for u in urls if u.path() and os.path.exists(str(u.path()))]

    def point(self, sender):
        """Pointer position in the window's own coordinates (x to the right, y downwards), as Tk uses them."""
        loc = self.view.convertPoint_fromView_(sender.draggingLocation(), None)
        height = self.view.bounds().size.height
        return float(loc.x), float(loc.y if self.view.isFlipped() else height - loc.y)

    def handle(self, kind, sender):
        try:
            if kind in ("enter", "update"):
                paths = self.paths(sender)
                if not paths:
                    return NSDragOperationNone
                x, y = self.point(sender)
                return NSDragOperationCopy if self.on_hover(paths, x, y) else NSDragOperationNone
            if kind == "exit":
                self.on_leave()
                return NSDragOperationNone
            if kind == "drop":
                paths = self.paths(sender)
                x, y = self.point(sender)
                self.on_leave()
                return bool(paths) and bool(self.on_drop(paths, x, y))
        except Exception:
            try:
                self.on_leave()
            except Exception:
                pass
        return NSDragOperationNone


def _define_category(view_class):
    """Teach Tk's content view the few methods AppKit calls on a drop target."""
    global _CATEGORY_DONE
    if _CATEGORY_DONE:
        return

    def route(view, kind, sender):
        handler = _HANDLERS.get(view)
        return handler.handle(kind, sender) if handler else NSDragOperationNone

    def entered(self, sender):
        return route(self, "enter", sender)

    def updated(self, sender):
        return route(self, "update", sender)

    def exited(self, sender):
        route(self, "exit", sender)

    def prepare(self, sender):
        return True

    def perform(self, sender):
        return bool(route(self, "drop", sender))

    def conclude(self, sender):
        pass

    boolean = objc._C_NSBOOL
    methods = [
        objc.selector(entered, selector=b"draggingEntered:", signature=b"Q@:@"),
        objc.selector(updated, selector=b"draggingUpdated:", signature=b"Q@:@"),
        objc.selector(exited, selector=b"draggingExited:", signature=b"v@:@"),
        objc.selector(prepare, selector=b"prepareForDragOperation:", signature=boolean + b"@:@"),
        objc.selector(perform, selector=b"performDragOperation:", signature=boolean + b"@:@"),
        objc.selector(conclude, selector=b"concludeDragOperation:", signature=b"v@:@"),
    ]
    objc.classAddMethods(view_class, methods)

    _CATEGORY_DONE = True


def find_window(title):
    for window in NSApp().windows():
        if str(window.title()) == title:
            return window
    return None


def install(root, on_hover, on_leave, on_drop):
    """Make the Tk window accept files dragged from Finder. Returns the handler, or None."""
    if not AVAILABLE:
        return None
    try:
        root.update_idletasks()
        window = find_window(root.title())
        if window is None:
            return None
        view = window.contentView()
        _define_category(view.__class__)
        handler = DropHandler(view, on_hover, on_leave, on_drop)
        _HANDLERS[view] = handler
        view.registerForDraggedTypes_([NSPasteboardTypeFileURL, "NSFilenamesPboardType"])
        _log(f"drop target installed on the window '{root.title()}'")
        return handler
    except Exception:
        return None


# ---------------------------------------------------------------------------------------------
# Dragging phone files out to Finder (as file promises)
# ---------------------------------------------------------------------------------------------

if AVAILABLE:
    class PromiseSource(NSObject, protocols=[objc.protocolNamed("NSFilePromiseProviderDelegate"),
                                             objc.protocolNamed("NSDraggingSource")]):
        """Is both the drag source and the delegate that delivers the promised files."""

        def initWithEntries_fetch_(self, entries, fetch):
            self = objc.super(PromiseSource, self).init()
            if self is None:
                return None
            self.entries, self.fetch = entries, fetch
            self.queue = NSOperationQueue.alloc().init()
            self.queue.setMaxConcurrentOperationCount_(1)       # one file at a time, like a normal copy
            return self

        # NSDraggingSource
        def draggingSession_sourceOperationMaskForDraggingContext_(self, session, context):
            _log("drag source: asked which operations are allowed")
            return NSDragOperationCopy

        def draggingSession_willBeginAtPoint_(self, session, point):
            _log(f"drag source: session will begin at {point.x:.0f},{point.y:.0f}")

        def draggingSession_movedToPoint_(self, session, point):
            _log(f"drag source: moved to {point.x:.0f},{point.y:.0f}") if not getattr(self, "_moved", False) else None
            self._moved = True

        def draggingSession_endedAtPoint_operation_(self, session, point, operation):
            _log(f"drag source: session ended at {point.x:.0f},{point.y:.0f} with operation {operation}")

        # NSFilePromiseProviderDelegate
        def filePromiseProvider_fileNameForType_(self, provider, file_type):
            name = self.entries[int(provider.userInfo()["index"])]["name"]
            _log(f"promise: Finder asked for the file name -> {name}")
            return name

        def operationQueueForFilePromiseProvider_(self, provider):
            return self.queue

        def filePromiseProvider_writePromiseToURL_completionHandler_(self, provider, url, completion):
            entry = self.entries[int(provider.userInfo()["index"])]
            _log(f"promise: Finder wants {entry['name']} written to {url.path()}")
            error = None
            try:
                ok, message = self.fetch(entry, str(url.path()))
                if not ok:
                    error = NSError.errorWithDomain_code_userInfo_(
                        "PhoneCopy", 1, {"NSLocalizedDescription": message or "The file could not be copied."})
            except Exception as exc:
                error = NSError.errorWithDomain_code_userInfo_("PhoneCopy", 2, {"NSLocalizedDescription": str(exc)})
            _log(f"promise: finished, error={error}")
            completion(error)


def start_drag(entries, fetch, window_title):
    """Begin dragging `entries` (dicts with name, path, is_dir) out of the window.

    `fetch(entry, destination_path)` is called on a background thread when Finder wants a file; it
    must copy it there and return (ok, message). Returns True if a drag was started.
    """
    if not AVAILABLE or not entries:
        return False
    try:
        window = find_window(window_title)
        event = NSApp().currentEvent()
        if window is None or event is None:
            return False
        # only a real mouse drag may start one: the left button must be down and the event a mouse event
        if not (NSEvent.pressedMouseButtons() & 1) or int(event.type()) not in (1, 6):
            return False
        view = window.contentView()
        source = PromiseSource.alloc().initWithEntries_fetch_(entries, fetch)
        _KEEP.append(source)
        del _KEEP[:-8]
        where = view.convertPoint_fromView_(event.locationInWindow(), None)
        workspace = NSWorkspace.sharedWorkspace()
        items = []
        for i, entry in enumerate(entries[:50]):
            uti = "public.folder" if entry["is_dir"] else "public.data"
            provider = NSFilePromiseProvider.alloc().initWithFileType_delegate_(uti, source)
            provider.setUserInfo_({"index": i})
            item = NSDraggingItem.alloc().initWithPasteboardWriter_(provider)
            ext = os.path.splitext(entry["name"])[1].lstrip(".")
            icon = workspace.iconForFileType_("public.folder" if entry["is_dir"] else (ext or "public.data"))
            icon.setSize_((40, 40))
            offset = min(i, 4) * 6
            item.setDraggingFrame_contents_(NSMakeRect(where.x - 20 + offset, where.y - 20 - offset, 40, 40), icon)
            items.append(item)
        session = view.beginDraggingSessionWithItems_event_source_(items, event, source)
        _log(f"drag session started with {len(items)} item(s), event type {int(event.type())}")
        try:
            session.setAnimatesToStartingPositionsOnCancelOrFail_(True)
        except Exception:
            pass
        return True
    except Exception:
        return False
