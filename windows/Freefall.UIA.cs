// Read-only helper for the Windows client. Build with the .NET Framework C# compiler.
// The client supplies an HWND and its expected process ID, never a title substring.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Automation;

internal static class FreefallUIA
{
    [StructLayout(LayoutKind.Sequential)]
    private struct Bounds { public int Left, Top, Right, Bottom; }

    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out int pid);
    [DllImport("dwmapi.dll")] private static extern int DwmGetWindowAttribute(
        IntPtr hwnd, int attribute, out Bounds bounds, int size);

    private static readonly Dictionary<ControlType, string> Roles = new Dictionary<ControlType, string> {
        {ControlType.Button, "AXButton"}, {ControlType.Edit, "AXTextField"},
        {ControlType.CheckBox, "AXCheckBox"}, {ControlType.RadioButton, "AXRadioButton"},
        {ControlType.ComboBox, "AXComboBox"}, {ControlType.Hyperlink, "AXLink"},
        {ControlType.MenuItem, "AXMenuItem"}, {ControlType.TabItem, "AXTab"},
        {ControlType.Slider, "AXSlider"}, {ControlType.ListItem, "AXRow"}
    };

    private static readonly List<object> rows = new List<object>();
    private static int budget = 600;
    private static bool truncated = false;

    private static Bounds Check(IntPtr hwnd, int expected)
    {
        int pid;
        Bounds b;
        // WGC uses the visible frame, excluding invisible resize borders.
        if (GetWindowThreadProcessId(hwnd, out pid) == 0 || pid != expected ||
            !IsWindowVisible(hwnd) || IsIconic(hwnd) ||
            DwmGetWindowAttribute(hwnd, 9, out b, Marshal.SizeOf(typeof(Bounds))) != 0)
            throw new InvalidOperationException();
        return b;
    }

    private static bool Safe(AutomationElement node, int pid)
    {
        // Check before reading a name or descending. Never request ValuePattern or TextPattern.
        return node.Current.ProcessId == pid && !node.Current.IsPassword && !node.Current.IsOffscreen;
    }

    private static void Visit(AutomationElement parent, int pid, Bounds b, int depth)
    {
        if (depth == 32) { truncated = true; return; }
        TreeWalker walker = TreeWalker.RawViewWalker;
        for (var node = walker.GetFirstChild(parent); node != null; node = walker.GetNextSibling(node))
        {
            if (--budget < 0 || rows.Count >= 150) { truncated = true; return; }
            if (!Safe(node, pid)) continue;
            string role;
            if (Roles.TryGetValue(node.Current.ControlType, out role))
            {
                var r = node.Current.BoundingRectangle;
                if (!r.IsEmpty && r.Width > 0 && r.Height > 0 &&
                    r.Left >= b.Left && r.Top >= b.Top && r.Right <= b.Right && r.Bottom <= b.Bottom)
                {
                    string title = node.Current.Name ?? "";
                    rows.Add(new {
                        role, title = title.Length > 200 ? title.Substring(0, 200) : title,
                        enabled = node.Current.IsEnabled,
                        x = (int)r.Left - b.Left, y = (int)r.Top - b.Top,
                        w = (int)r.Width, h = (int)r.Height
                    });
                }
            }
            Visit(node, pid, b, depth + 1);
        }
    }

    [MTAThread]
    private static int Main(string[] args)
    {
        try
        {
            if (args.Length != 2 || !SetProcessDpiAwarenessContext(new IntPtr(-4))) return 1;
            var hwnd = new IntPtr(long.Parse(args[0], CultureInfo.InvariantCulture));
            int pid = int.Parse(args[1], CultureInfo.InvariantCulture);
            var b = Check(hwnd, pid);
            var root = AutomationElement.FromHandle(hwnd);
            if (root == null || !Safe(root, pid)) return 2;
            Visit(root, pid, b, 0);
            if (!b.Equals(Check(hwnd, pid))) return 3;
            Console.OutputEncoding = new UTF8Encoding(false);
            Console.WriteLine(new JavaScriptSerializer().Serialize(new {
                width = b.Right - b.Left, height = b.Bottom - b.Top,
                elements = rows, truncated
            }));
            return 0;
        }
        catch (Exception) { return 4; } // No partial tree or application text on failure.
    }
}
