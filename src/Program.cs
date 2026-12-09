using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace WTMapRecorder
{
    internal sealed class Options
    {
        internal string Output = "recordings", Key;
        internal bool Check, Map = true, Pooled = true, Help, Version;
        internal static Options Parse(string[] args)
        {
            var options = new Options();
            for (int i = 0; i < args.Length; i++) {
                switch (args[i]) {
                    case "--output": case "--hotkey":
                        string name = args[i];
                        if (++i >= args.Length || String.IsNullOrWhiteSpace(args[i]))
                            throw new ArgumentException(name + " 缺少参数");
                        if (name == "--output") options.Output = args[i]; else options.Key = args[i];
                        break;
                    case "--check": options.Check = true; break;
                    case "--map-transport":
                        if (++i >= args.Length || (args[i] != "pooled" && args[i] != "adaptive"))
                            throw new ArgumentException("--map-transport 需要 pooled 或 adaptive");
                        options.Pooled = args[i] == "pooled";
                        break;
                    case "--telemetry": options.Map = true; break;
                    case "--no-telemetry": options.Map = false; break;
                    case "--full-frames": break;
                    case "--version": options.Version = true; break;
                    case "--help": case "-h": options.Help = true; break;
                    default: throw new ArgumentException("未知参数 " + args[i]);
                }
            }
            return options;
        }
    }

    // Never carry a baseline across focus, geometry or capture-session changes.
    internal sealed class Source : IDisposable
    {
        internal DesktopReader Reader;
        internal GameTarget Target { get; private set; }
        internal int Generation { get; private set; }
        internal string Status { get; private set; }
        private double retryAt, lastFrame;
        internal bool Read(out double stamp)
        {
            stamp = 0;
            GameTarget current = Desktop.ForegroundGame();
            if (Target == null ? current != null : !Target.Same(current)) {
                Dispose();
                Target = current;
                Generation++;
                retryAt = lastFrame = 0;
            }
            if (current == null) { Status = "等待前台游戏窗口"; return false; }
            if (Desktop.Now() < retryAt) return false;
            try {
                if (Reader == null) Reader = new DesktopReader(current);
                bool got = Reader.TryRead(out stamp);
                if (got) lastFrame = stamp;
                Status = lastFrame == 0 ? "已识别游戏，等待第一张 DXGI 画面" :
                    Desktop.Now() - lastFrame > 1 ? "超过 1 秒未收到新的 DXGI 画面" : "正在采样";
                return got;
            } catch (COMException ex) { Status = ex.Message; }
              catch (InvalidOperationException ex) { Status = ex.Message; }
            if (Reader != null) { Dispose(); Generation++; }
            lastFrame = 0;
            retryAt = Desktop.Now() + .5;
            return false;
        }
        public void Dispose()
        {
            if (Reader != null) { Reader.Dispose(); Reader = null; }
        }
    }

    internal static class Program
    {
        internal const string Version = "0.6.6";
        private static readonly ManualResetEvent Stop = new ManualResetEvent(false);
        internal static int Main(string[] args)
        {
            try {
                Console.OutputEncoding = new UTF8Encoding(false);
                Options options = Options.Parse(args);
                if (options.Help) {
                    Console.WriteLine("WTMapRecorder [--check] [--hotkey Ctrl+V|F8|middle|x1|x2] [--output 目录] [--map-transport pooled|adaptive] [--no-telemetry] [--version]");
                    return 0;
                }
                if (options.Version) { Console.WriteLine("WTMapRecorder " + Version); return 0; }
                if (Desktop.SetThreadDpiAwarenessContext(new IntPtr(-4)) == IntPtr.Zero)
                    throw new InvalidOperationException("无法启用物理像素坐标");
                Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e) { e.Cancel = true; Stop.Set(); };
                string batch = (options.Check ? "check-" : "") + DateTime.Now.ToString("yyyyMMdd-HHmmss-") +
                    Guid.NewGuid().ToString("N").Substring(0,8);
                string dir = Path.GetFullPath(Path.Combine(options.Output, batch));
                Directory.CreateDirectory(dir);
                using (var console = new RecorderConsole())
                using (var source = new Source()) {
                    console.Log("WTMapRecorder " + Version + "   DXGI 桌面复制\n输出目录  " + dir);
                    return options.Check ? Check(source,dir,console) : Record(source,dir,options,console);
                }
            } catch (Exception e) { Console.Error.WriteLine("采集失败  " + e.Message); return 2; }
        }

        private static void Marks(Binding binding, EventRecorder writer, Telemetry map,
                                  GameTarget target, string status, bool matchingOnly = false)
        {
            Mark mark;
            while (binding.TryTake(out mark, matchingOnly ? target : null)) {
                var context = new Dictionary<string, object> {
                    {"image_mode","full"}, {"config",new Dictionary<string,object>{{"hotkey",binding.Text}}},
                    {"timing_ms", new Dictionary<string,object>{{"interval",80},{"pre",360},{"post",720}}},
                    {"capture_status_at_dispatch",status},
                    {"trigger_to_dispatch_ms",Math.Round((Desktop.Now()-mark.At)*1000)}
                };
                if (map != null) context["telemetry_at_trigger"] = map.Snapshot(mark.At);
                if (!mark.Target.Same(target)) {
                    writer.Reset("game_window_changed");
                    writer.Mark(mark.At,mark.Utc,context);
                    writer.Reset("no_verified_window");
                } else {
                    context["capture"] = target.Metadata();
                    writer.Mark(mark.At,mark.Utc,context);
                }
            }
        }

        private static int Record(Source source, string dir, Options options, RecorderConsole console)
        {
            using (var writer = new EventRecorder(dir,Version,console.Log))
            using (var map = options.Map ? new Telemetry(dir, console.Log, options.Pooled) : null)
            using (var binding = new Binding(options.Key ?? Binding.Saved())) {
                if (map != null) map.Start();
                string telemetryMode = options.Pooled ? "复用连接，目标 8 Hz" : "自适应请求头";
                console.Log("标记键  " + binding.Text + "   8111  " + (map == null ? "关闭" : telemetryMode) +
                    "\n请回到游戏照常点标，按 Ctrl+C 结束。");
                binding.Start();
                string last = null;
                while (!Stop.WaitOne(0)) {
                    double start = Desktop.Now(), stamp;
                    int generation = source.Generation;
                    GameTarget previous = source.Target;
                    string previousStatus = source.Status;
                    bool got = source.Read(out stamp);
                    if (generation != source.Generation) {
                        // A mark can arrive between reads, just before Alt+Tab.
                        // Consume it against its own window before dropping the pre-roll.
                        if (previous != null) Marks(binding,writer,map,previous,previousStatus,true);
                        writer.Reset("game_window_changed");
                    }
                    Marks(binding,writer,map,source.Target,source.Status);
                    if (got) {
                        var reader = source.Reader;
                        var t = reader.Target;
                        writer.Frame(RecordedFrame.Encode(reader.Pixels,t.Width,t.Height,t.Width*4,stamp,stamp,
                                                          map == null ? null : map.Snapshot(stamp)));
                    }
                    Marks(binding,writer,map,source.Target,source.Status);
                    writer.Advance(Desktop.Now());
                    if (source.Status != last) { last = source.Status; console.Log(last); }
                    Stop.WaitOne(Math.Max(0,(int)(1000*(start+EventRecorder.Interval-Desktop.Now()))));
                }
                binding.StopPolling();
                Marks(binding,writer,map,source.Target,source.Status);
                writer.Reset("stopped");
                console.Log("正在写完 " + writer.Count + " 个标记事件。");
            }
            console.Log("已完成  " + dir);
            return 0;
        }

        private static byte[] PreviewGrid(DesktopReader reader)
        {
            int w = reader.Target.Width, h = reader.Target.Height;
            var grid = new byte[((w+7)/8)*((h+7)/8)*3];
            int at = 0;
            for (int y=0; y<h; y+=8)
                for (int x=0; x<w; x+=8) {
                    int pixel = (y*w+x)*4;
                    for (int c=0; c<3; c++) grid[at++] = reader.Pixels[pixel+c];
                }
            return grid;
        }

        private static int Check(Source source, string dir, RecorderConsole console)
        {
            double deadline = Desktop.Now()+45, firstStamp=0;
            byte[] firstGrid=null, firstJpeg=null;
            bool changed=false;
            var report = new Dictionary<string, object>{{"version",Version},{"backend","DXGI Desktop Duplication"},{"status","timeout"}};
            console.Log("请切回游戏并移动视角两三秒。");
            while (Desktop.Now()<deadline && !Stop.WaitOne(40)) {
                double stamp;
                int generation=source.Generation;
                bool got=source.Read(out stamp);
                if (generation!=source.Generation) firstGrid=null;
                if (!got || (firstGrid!=null && stamp-firstStamp<1)) continue;
                var r=source.Reader;
                var t=r.Target;
                var grid=PreviewGrid(r);
                var frame=RecordedFrame.Encode(r.Pixels,t.Width,t.Height,t.Width*4,stamp,stamp,null);
                if (firstGrid==null) { firstGrid=grid; firstStamp=stamp; firstJpeg=frame.Jpeg; continue; }
                int different=0;
                for (int i=0; i<grid.Length; i+=3)
                    if (Math.Abs(grid[i]-firstGrid[i])>6 || Math.Abs(grid[i+1]-firstGrid[i+1])>6 ||
                        Math.Abs(grid[i+2]-firstGrid[i+2])>6) different++;
                double fraction=different/(double)(grid.Length/3);
                changed=fraction>=.002;
                File.WriteAllBytes(Path.Combine(dir,"game-1.jpg"),firstJpeg);
                File.WriteAllBytes(Path.Combine(dir,"game-2.jpg"),frame.Jpeg);
                report["status"]=changed?"changed":"no_visible_change";
                report["changed_pixel_fraction"]=fraction;
                report["interval_ms"]=Math.Round((stamp-firstStamp)*1000);
                report["capture"]=t.Metadata();
                break;
            }
            report["last_message"]=source.Status;
            File.WriteAllText(Path.Combine(dir,"check.json"),new JavaScriptSerializer().Serialize(report),new UTF8Encoding(false));
            console.Log(changed?"已检测到画面更新，请核对两张完整游戏图。":"未确认画面更新。"+source.Status);
            return changed?0:1;
        }
    }
}
