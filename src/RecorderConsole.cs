using System;
using System.Collections.Concurrent;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;

namespace WTMapRecorder
{
    // Selecting text in conhost, or a full redirected pipe, can block WriteLine.
    // Neither the capture loop nor the event writer may wait for the console.
    internal sealed class RecorderConsole : IDisposable
    {
        const uint QuickEdit = 0x40, ExtendedFlags = 0x80;
        [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int id);
        [DllImport("kernel32.dll")] static extern bool GetConsoleMode(IntPtr handle, out uint mode);
        [DllImport("kernel32.dll")] static extern bool SetConsoleMode(IntPtr handle, uint mode);

        readonly BlockingCollection<string> lines = new BlockingCollection<string>(128);
        readonly Thread printer;
        readonly IntPtr input = GetStdHandle(-10);
        readonly bool restoreQuickEdit;

        internal RecorderConsole()
        {
            uint mode;
            restoreQuickEdit = GetConsoleMode(input, out mode) && (mode & QuickEdit) != 0 &&
                SetConsoleMode(input, (mode | ExtendedFlags) & ~QuickEdit);
            printer = new Thread(Print) { IsBackground = true, Name = "Recorder console" };
            printer.Start();
        }

        internal void Log(string line) { lines.TryAdd(line); }

        void Print()
        {
            try {
                foreach (string line in lines.GetConsumingEnumerable()) Console.WriteLine(line);
            } catch (IOException) { /* The output pipe was closed. */ }
        }

        public void Dispose()
        {
            lines.CompleteAdding();
            if (printer.Join(500)) lines.Dispose();
            uint mode;
            if (restoreQuickEdit && GetConsoleMode(input, out mode))
                SetConsoleMode(input, mode | ExtendedFlags | QuickEdit);
        }
    }
}
