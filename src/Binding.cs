using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace WTMapRecorder
{
    internal sealed class Mark
    {
        internal double At;
        internal DateTime Utc;
        internal GameTarget Target;
    }

    internal sealed class Binding : IDisposable
    {
        internal readonly string Text;
        private readonly List<int> keys = new List<int>();
        private readonly ManualResetEvent stop = new ManualResetEvent(false);
        private readonly ConcurrentQueue<Mark> marks = new ConcurrentQueue<Mark>();
        private Thread thread;
        private volatile bool overflow;
        private static readonly Dictionary<string, int> aliases = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase) {
            {"ctrl",17},{"control",17},{"alt",18},{"shift",16},{"win",91},{"cmd",91},{"meta",91},
            {"middle",4},{"x1",5},{"x2",6},{"esc",27},{"enter",13},{"pageup",33},{"pagedown",34},
            {"printscreen",44},{"scrolllock",145},{"capslock",20},{"numlock",144},{"backspace",8}
        };
        internal static string Saved()
        {
            var path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                    "WTMapDistance", "config.json");
            try {
                var config = new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText(path));
                object value;
                if (config != null && config.TryGetValue("hotkey", out value) && value is string &&
                    !String.IsNullOrWhiteSpace((string)value)) return (string)value;
            } catch (IOException) {} catch (UnauthorizedAccessException) {} catch (ArgumentException) {} catch (InvalidOperationException) {}
            return "Ctrl+V";
        }
        internal Binding(string text)
        {
            Text = text;
            foreach (var part in text.Split('+')) {
                string token = part.Trim().Trim('<','>').Replace("_","").Replace(" ","");
                int vk;
                Keys parsed;
                if (!aliases.TryGetValue(token, out vk)) {
                    if (token.Length == 1) {
                        short mapped = Desktop.VkKeyScan(Char.ToLowerInvariant(token[0]));
                        if (mapped == -1) throw new ArgumentException("当前键盘布局没有此键 " + part);
                        vk = mapped & 255;
                        if ((mapped & 256) != 0) keys.Add(16);
                        if ((mapped & 512) != 0) keys.Add(17);
                        if ((mapped & 1024) != 0) keys.Add(18);
                    } else if (Enum.TryParse<Keys>(token, true, out parsed) && Enum.IsDefined(typeof(Keys), parsed) &&
                               (int)parsed > 0 && (int)parsed < 256) vk = (int)parsed;
                    else throw new ArgumentException("无法识别标记键 " + part);
                }
                if (!keys.Contains(vk)) keys.Add(vk);
            }
        }
        internal void Start()
        {
            thread = new Thread(Poll) {IsBackground=true, Name="Marker binding"};
            thread.Start();
        }
        private bool Down()
        {
            foreach (int key in keys)
                if (Desktop.GetAsyncKeyState(key) >= 0 && !(key == 91 && Desktop.GetAsyncKeyState(92) < 0)) return false;
            return true;
        }
        private void Poll()
        {
            Desktop.SetThreadDpiAwarenessContext(new IntPtr(-4));
            bool held = Down();
            while (!stop.WaitOne(4)) {
                bool down = Down();
                if (!held && down) {
                    double at = Desktop.Now();
                    DateTime utc = DateTime.UtcNow;
                    GameTarget game = Desktop.ForegroundGame();
                    if (game != null) {
                        if (marks.Count >= 64) { overflow=true; return; }
                        marks.Enqueue(new Mark {At=at,Utc=utc,Target=game});
                    }
                }
                held = down;
            }
        }
        internal bool TryTake(out Mark mark, GameTarget onlyFrom)
        {
            if (overflow) throw new IOException("点标队列已满，采集已停止");
            // The sampling thread is the only consumer. Leave marks for the new
            // foreground window in the queue until its capture history is active.
            if (onlyFrom != null && (!marks.TryPeek(out mark) || !onlyFrom.Same(mark.Target))) return false;
            return marks.TryDequeue(out mark);
        }
        internal void StopPolling()
        {
            stop.Set();
            if (thread != null) { thread.Join(); thread = null; }
        }
        public void Dispose()
        {
            StopPolling();
            stop.Dispose();
        }
    }
}
