using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace WTMapRecorderNative
{
    internal sealed class GameTarget
    {
        internal IntPtr Window;
        internal uint ProcessId;
        internal int X, Y, Width, Height;

        internal bool Same(GameTarget other)
        {
            return other != null && Window == other.Window && ProcessId == other.ProcessId &&
                X == other.X && Y == other.Y && Width == other.Width && Height == other.Height;
        }

        internal Dictionary<string, object> Metadata()
        {
            return new Dictionary<string, object> {
                {"backend", "DXGI Desktop Duplication"}, {"client_px", new int[] {X,Y,Width,Height}}
            };
        }
    }

    internal static class Desktop
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct Rect { public int Left, Top, Right, Bottom; }
        [StructLayout(LayoutKind.Sequential)]
        private struct Point { public int X, Y; }
        [DllImport("user32.dll")] internal static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] internal static extern short GetAsyncKeyState(int key);
        [DllImport("user32.dll", CharSet=CharSet.Unicode)] internal static extern short VkKeyScan(char key);
        [DllImport("user32.dll")] internal static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
        [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr window);
        [DllImport("user32.dll")] private static extern bool GetClientRect(IntPtr window, out Rect rect);
        [DllImport("user32.dll")] private static extern bool ClientToScreen(IntPtr window, ref Point point);
        [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
        [DllImport("kernel32.dll")] private static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
        private static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder path, ref int length);
        [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);

        internal static double Now() { return Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency; }

        internal static GameTarget ForegroundGame()
        {
            IntPtr window = GetForegroundWindow();
            uint pid;
            if (window == IntPtr.Zero || IsIconic(window) || GetWindowThreadProcessId(window, out pid) == 0)
                return null;
            IntPtr process = OpenProcess(0x1000, false, pid);
            if (process == IntPtr.Zero) return null;
            try {
                var path = new StringBuilder(1024);
                int count = path.Capacity;
                if (!QueryFullProcessImageName(process, 0, path, ref count)) return null;
                string name = Path.GetFileName(path.ToString());
                if (!String.Equals(name, "aces.exe", StringComparison.OrdinalIgnoreCase) &&
                    !String.Equals(name, "aces64.exe", StringComparison.OrdinalIgnoreCase)) return null;
            } finally { CloseHandle(process); }
            Rect rect;
            Point origin = new Point();
            if (!GetClientRect(window, out rect) || !ClientToScreen(window, ref origin) ||
                rect.Right <= 0 || rect.Bottom <= 0 || window != GetForegroundWindow()) return null;
            return new GameTarget {Window=window, ProcessId=pid, X=origin.X, Y=origin.Y,
                Width=rect.Right, Height=rect.Bottom};
        }
    }

    internal sealed class DesktopReader : IDisposable
    {
        [DllImport("wtmd_dxgi.dll", CallingConvention=CallingConvention.Cdecl)]
        private static extern int wtmd_dxgi_open(IntPtr window, out IntPtr session);
        [DllImport("wtmd_dxgi.dll", CallingConvention=CallingConvention.Cdecl)]
        private static extern int wtmd_dxgi_read(IntPtr session, int x, int y, int width, int height,
            [Out] byte[] pixels, out long present);
        [DllImport("wtmd_dxgi.dll", CallingConvention=CallingConvention.Cdecl)]
        private static extern void wtmd_dxgi_close(IntPtr session);
        private IntPtr session;
        internal readonly GameTarget Target;
        internal readonly byte[] Pixels;
        internal DesktopReader(GameTarget target)
        {
            Target = target;
            Pixels = new byte[checked(target.Width * target.Height * 4)];
            int hr = wtmd_dxgi_open(target.Window, out session);
            if (hr < 0) throw new COMException("无法启动 DXGI 捕获 (0x" + hr.ToString("X8") + ")", hr);
        }
        internal bool TryRead(out double stamp)
        {
            stamp = 0;
            if (!Target.Same(Desktop.ForegroundGame())) throw new InvalidOperationException("游戏窗口已切换");
            long present;
            int hr = wtmd_dxgi_read(session, Target.X, Target.Y, Target.Width, Target.Height, Pixels, out present);
            if (hr < 0) throw new COMException("DXGI 输出不可用或游戏跨屏 (0x" + hr.ToString("X8") + ")", hr);
            if (hr != 0) return false;
            if (!Target.Same(Desktop.ForegroundGame())) throw new InvalidOperationException("取帧时游戏窗口已切换");
            stamp = present / (double)Stopwatch.Frequency;
            return true;
        }
        public void Dispose()
        {
            if (session != IntPtr.Zero) { wtmd_dxgi_close(session); session = IntPtr.Zero; }
        }
    }
}
