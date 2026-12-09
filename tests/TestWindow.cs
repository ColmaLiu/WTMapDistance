// The live test builds this fixture as aces.exe so the release's foreground
// filter and hotkey path run exactly as they do with a game.
using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;

internal sealed class TestWindow : Form
{
    [DllImport("user32.dll")]
    static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")]
    static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr FindWindow(string cls, string title);

    readonly Timer clock = new Timer {Interval = 30};
    int frame;
    readonly bool decoy;

    TestWindow(bool decoy)
    {
        this.decoy = decoy;
        Text = decoy ? "Recorder QA - other application" : "Recorder QA - simulated game";
        FormBorderStyle = FormBorderStyle.None;
        AutoScaleMode = AutoScaleMode.None;
        ClientSize = new Size(480, 320);
        StartPosition = FormStartPosition.CenterScreen;
        DoubleBuffered = true;
        TopMost = true;
        clock.Tick += delegate { frame++; Invalidate(); };
        Shown += delegate { Activate(); clock.Start(); };
        FormClosed += delegate { clock.Dispose(); };
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        e.Graphics.Clear(decoy ? Color.White : Color.FromArgb(34, 184, 98));
        if (decoy) return;
        using (var brush = new SolidBrush(frame % 4 < 2 ? Color.FromArgb(226, 68, 38) : Color.FromArgb(44, 84, 218)))
            e.Graphics.FillRectangle(brush, 64, 64, 352, 192);
    }

    protected override void WndProc(ref Message m)
    {
        // The foreground fixture hands focus to its own decoy. A background
        // test runner does not always have permission to activate another window.
        if (m.Msg == 0x8031 && !decoy)
        {
            var other = FindWindow(null, "Recorder QA - other application");
            if (other != IntPtr.Zero && other == m.WParam) SetForegroundWindow(other);
        }
        base.WndProc(ref m);
    }

    [STAThread]
    static void Main(string[] args)
    {
        SetThreadDpiAwarenessContext(new IntPtr(-4));
        Application.Run(new TestWindow(args.Length > 0 && args[0] == "decoy"));
    }
}
