using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace WTMapRecorderNative
{
    internal sealed class Options
    {
        internal string Output = "recordings", Key;
        internal bool Check, Map = true, Help, Version;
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
        internal int Generation { get; private set; }
        internal string Status { get; private set; }
        private double retryAt;
        internal bool Read(out double stamp)
        {
            stamp = 0;
            GameTarget current = Desktop.ForegroundGame();
            if (Reader != null && !Reader.Target.Same(current)) Dispose();
            if (current == null) { Status = "等待前台游戏窗口"; return false; }
            if (Desktop.Now() < retryAt) return false;
            try {
                if (Reader == null) { Reader = new DesktopReader(current); Generation++; }
                Status = "正在采样";
                return Reader.TryRead(out stamp);
            } catch (COMException ex) { Status = ex.Message; }
              catch (InvalidOperationException ex) { Status = ex.Message; }
            Dispose();
            retryAt = Desktop.Now() + .5;
            return false;
        }
        public void Dispose()
        {
            if (Reader != null) { Reader.Dispose(); Reader = null; Generation++; }
        }
    }

    internal static class Program
    {
        internal const string Version = "0.6.0.native1";
        private static readonly ManualResetEvent Stop = new ManualResetEvent(false);
        internal static int Main(string[] args)
        {
            try {
                Console.OutputEncoding = new UTF8Encoding(false);
                Options options = Options.Parse(args);
                if (options.Help) {
                    Console.WriteLine("WTMapRecorderNative [--check] [--hotkey Ctrl+V|F8|middle|x1|x2] [--output 目录] [--no-telemetry] [--version]");
                    return 0;
                }
                if (options.Version) { Console.WriteLine("WTMapRecorderNative " + Version); return 0; }
                if (Desktop.SetThreadDpiAwarenessContext(new IntPtr(-4)) == IntPtr.Zero)
                    throw new InvalidOperationException("无法启用物理像素坐标");
                Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e) { e.Cancel = true; Stop.Set(); };
                string batch = (options.Check ? "check-" : "") + DateTime.Now.ToString("yyyyMMdd-HHmmss-") +
                    Guid.NewGuid().ToString("N").Substring(0,8);
                string dir = Path.GetFullPath(Path.Combine(options.Output, batch));
                Directory.CreateDirectory(dir);
                Console.WriteLine("WTMapRecorderNative " + Version + "   DXGI 桌面复制\n输出目录  " + dir);
                using (var source = new Source()) {
                    return options.Check ? Check(source,dir) : Record(source,dir,options);
                }
            } catch (Exception e) { Console.Error.WriteLine("采集失败  " + e.Message); return 2; }
        }

        private static void Marks(Binding binding, Source source, EventRecorder writer, Telemetry map)
        {
            Mark mark;
            while (binding.TryTake(out mark)) {
                var context = new Dictionary<string, object> {
                    {"image_mode","full"}, {"config",new Dictionary<string,object>{{"hotkey",binding.Text}}},
                    {"timing_ms", new Dictionary<string,object>{{"interval",80},{"pre",360},{"post",720}}}
                };
                var target = source.Reader == null ? null : source.Reader.Target;
                if (target == null || target.Window != mark.Window || target.ProcessId != mark.Pid) {
                    writer.Reset("game_window_changed");
                    writer.Mark(mark.At,mark.Utc,context);
                    writer.Reset("no_verified_window");
                } else {
                    context["capture"] = target.Metadata();
                    if (map != null) context["telemetry_at_trigger"] = map.Snapshot(mark.At);
                    writer.Mark(mark.At,mark.Utc,context);
                }
            }
        }

        private static int Record(Source source, string dir, Options options)
        {
            using (var writer = new EventRecorder(dir,Version))
            using (var map = options.Map ? new Telemetry(dir) : null)
            using (var binding = new Binding(options.Key ?? Binding.Saved())) {
                if (map != null) map.Start();
                Console.WriteLine("标记键  " + binding.Text + "   8111  " + (map == null ? "关闭" : "开启") +
                    "\n请回到游戏照常点标，按 Ctrl+C 结束。");
                binding.Start();
                string last = null;
                while (!Stop.WaitOne(0)) {
                    double start = Desktop.Now(), stamp;
                    int generation = source.Generation;
                    bool got = source.Read(out stamp);
                    if (generation != source.Generation) writer.Reset("game_window_changed");
                    Marks(binding,source,writer,map);
                    if (got) {
                        var reader = source.Reader;
                        var t = reader.Target;
                        writer.Frame(RecordedFrame.Encode(reader.Pixels,t.Width,t.Height,t.Width*4,stamp,stamp,
                                                          map == null ? null : map.Snapshot(stamp)));
                    }
                    Marks(binding,source,writer,map);
                    writer.Advance(Desktop.Now());
                    if (source.Status != last) { last = source.Status; Console.WriteLine(last); }
                    Stop.WaitOne(Math.Max(0,(int)(1000*(start+EventRecorder.Interval-Desktop.Now()))));
                }
                Marks(binding,source,writer,map);
                writer.Reset("stopped");
                Console.WriteLine("正在写完 " + writer.Count + " 个标记事件。");
            }
            Console.WriteLine("已完成  " + dir);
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

        private static int Check(Source source, string dir)
        {
            double deadline = Desktop.Now()+45, firstStamp=0;
            byte[] firstGrid=null, firstJpeg=null;
            bool changed=false;
            var report = new Dictionary<string, object>{{"version",Version},{"backend","DXGI Desktop Duplication"},{"status","timeout"}};
            Console.WriteLine("请切回游戏并移动视角两三秒。");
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
            Console.WriteLine(changed?"已检测到画面更新，请核对两张完整游戏图。":"未确认画面更新。"+source.Status);
            return changed?0:1;
        }
    }
}
