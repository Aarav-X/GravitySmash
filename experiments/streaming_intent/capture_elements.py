"""Read an app's Accessibility tree once, read-only, and save its actionable elements.

Usage: python capture_elements.py <bundle id> <out.json>
Only reads attributes; never presses, focuses or sets anything.
"""
import json
import sys

import ApplicationServices as AS
from AppKit import NSRunningApplication

ROLES = {"AXButton", "AXLink", "AXTextField", "AXTextArea", "AXCheckBox", "AXMenuButton", "AXRadioButton",
         "AXTab", "AXPopUpButton", "AXTreeItem", "AXRow", "AXComboBox", "AXSearchField"}


def attr(elem, name):
    err, val = AS.AXUIElementCopyAttributeValue(elem, name, None)
    return val if err == 0 else None


def label(elem):
    for name in ("AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue", "AXHelp"):
        v = attr(elem, name)
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())[:80]
    return ""


def walk(elem, depth, out, seen):
    if depth > 40 or len(seen) > 20000:
        return
    seen.add(id(elem))
    role = attr(elem, "AXRole") or ""
    if role in ROLES:
        name = label(elem)
        if not name:  # rows and tree items often carry their name on a child text
            for child in attr(elem, "AXChildren") or []:
                name = label(child)
                if name:
                    break
        if name:
            out.append({"role": role.removeprefix("AX").lower(), "name": name})
    for child in attr(elem, "AXChildren") or []:
        walk(child, depth + 1, out, seen)


def main(bundle, path):
    if not AS.AXIsProcessTrusted():
        sys.exit("This process needs the Accessibility permission (System Settings > Privacy & Security > Accessibility).")
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle)
    if not apps:
        sys.exit(f"{bundle} is not running")
    app = AS.AXUIElementCreateApplication(apps[0].processIdentifier())
    out = []
    for window in attr(app, "AXWindows") or []:
        walk(window, 0, out, set())
    unique = list({(e["role"], e["name"]): e for e in out}.values())
    json.dump(unique, open(path, "w"), indent=1, ensure_ascii=False)
    print(f"{len(unique)} elements from {bundle} -> {path}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
