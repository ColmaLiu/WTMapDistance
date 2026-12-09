using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace WTMapRecorder
{
    internal sealed class RecordedFrame
    {
        static readonly ImageCodecInfo JpegCodec =
            ImageCodecInfo.GetImageEncoders().Single(c => c.FormatID == ImageFormat.Jpeg.Guid);

        public readonly int Width, Height;
        public readonly double Start, End;
        public readonly byte[] Jpeg;
        public readonly bool Blank;
        public readonly Dictionary<string, object> Telemetry;

        RecordedFrame(int width, int height, double start, double end, byte[] jpeg,
                      bool blank, Dictionary<string, object> telemetry)
        {
            Width = width;
            Height = height;
            Start = start;
            End = end;
            Jpeg = jpeg;
            Blank = blank;
            Telemetry = telemetry;
        }

        // The capture buffer may be reused as soon as Encode returns. Only the
        // JPEG and the matching immutable telemetry snapshot enter the pre-roll.
        public static RecordedFrame Encode(byte[] bgra, int width, int height, int stride,
                                           double start, double end, Dictionary<string, object> telemetry)
        {
            if (width <= 0 || height <= 0 || stride < 4L * width || stride % 4 != 0 ||
                bgra == null || (long)stride * height > bgra.Length)
                throw new ArgumentException("Invalid top-down BGRA frame.");
            if (double.IsNaN(start) || double.IsInfinity(start) || double.IsNaN(end) ||
                double.IsInfinity(end) || end < start)
                throw new ArgumentException("Invalid frame timestamps.");

            bool blank = IsBlank(bgra, width, height, stride);
            GCHandle pinned = GCHandle.Alloc(bgra, GCHandleType.Pinned);
            try
            {
                using (var image = new Bitmap(width, height, stride, PixelFormat.Format32bppRgb,
                                              pinned.AddrOfPinnedObject()))
                using (var stream = new MemoryStream())
                using (var options = new EncoderParameters(1))
                {
                    options.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, 88L);
                    image.Save(stream, JpegCodec, options);
                    return new RecordedFrame(width, height, start, end, stream.ToArray(), blank, telemetry);
                }
            }
            finally { pinned.Free(); }
        }

        static bool IsBlank(byte[] pixels, int width, int height, int stride)
        {
            int low = 255, high = 0;
            for (int row = 0; row < height; row++)
            {
                int first = row * stride;
                int end = first + width * 4;
                for (int i = first; i < end; i += 4)
                {
                    low = Math.Min(low, Math.Min(pixels[i], Math.Min(pixels[i + 1], pixels[i + 2])));
                    high = Math.Max(high, Math.Max(pixels[i], Math.Max(pixels[i + 1], pixels[i + 2])));
                    if (high > 6 && high - low > 3)
                        return false;
                }
            }
            return true;
        }
    }

    internal sealed class MarkerEvent
    {
        public int Number;
        public double At;
        public DateTime Utc;
        public Dictionary<string, object> Context;
        public readonly List<RecordedFrame> Before = new List<RecordedFrame>();
        public readonly List<RecordedFrame> After = new List<RecordedFrame>();
        public string Reason = "";
    }

    // Call the input methods on the sampling thread. A single writer keeps
    // event order and cross-event checks deterministic without blocking capture
    // on every disk write.
    internal sealed class EventRecorder : IDisposable
    {
        public const double Interval = .08, Before = .36, After = .72;
        readonly string runDirectory, version;
        readonly Action<string> report;
        readonly Queue<RecordedFrame> history = new Queue<RecordedFrame>(8);
        readonly BlockingCollection<MarkerEvent> writes = new BlockingCollection<MarkerEvent>(2);
        readonly Task writer;
        MarkerEvent pending;
        bool disposed;
        string previousStaticDigest;
        double firstStaticTime;
        public int Count { get; private set; }

        public EventRecorder(string runDirectory, string version, Action<string> report = null)
        {
            this.runDirectory = Path.GetFullPath(runDirectory);
            this.version = version;
            this.report = report ?? Console.WriteLine;
            Directory.CreateDirectory(this.runDirectory);
            writer = Task.Factory.StartNew(WriteQueued, CancellationToken.None,
                                            TaskCreationOptions.LongRunning, TaskScheduler.Default);
        }

        public void Frame(RecordedFrame frame)
        {
            if (history.Count == 8) history.Dequeue();
            history.Enqueue(frame);
            if (pending != null && frame.Start >= pending.At && frame.End <= pending.At + After)
                pending.After.Add(frame);
        }

        public void Mark(double at, DateTime utc, Dictionary<string, object> context)
        {
            if (pending != null)
            {
                pending.After.RemoveAll(f => f.End >= at);
                Finish(at > pending.At + After ? "" : "next_marker");
            }
            pending = new MarkerEvent {Number = ++Count, At = at, Utc = utc, Context = context};
            foreach (var frame in history)
            {
                if (at - Before <= frame.Start && frame.End < at)
                    pending.Before.Add(frame);
                else if (at <= frame.Start && frame.End <= at + After)
                    pending.After.Add(frame);
            }
        }

        public void Advance(double now)
        {
            if (writer.IsFaulted) writer.GetAwaiter().GetResult();
            if (pending != null && now >= pending.At + After) Finish("");
        }

        public void Reset(string reason)
        {
            history.Clear();
            Finish(reason);
        }

        void Finish(string reason)
        {
            if (pending == null) return;
            pending.Reason = reason;
            while (!writes.TryAdd(pending, 50))
                if (writer.IsFaulted) writer.GetAwaiter().GetResult();
            pending = null;
        }

        public void Dispose()
        {
            if (disposed) return;
            disposed = true;
            try { Reset("stopped"); }
            finally
            {
                writes.CompleteAdding();
                try { writer.GetAwaiter().GetResult(); }
                finally { writes.Dispose(); }
            }
        }

        void WriteQueued()
        {
            foreach (var e in writes.GetConsumingEnumerable()) Save(e);
        }

        static IEnumerable<KeyValuePair<string, RecordedFrame>> NumberFrames(MarkerEvent e)
        {
            for (int i = 0; i < e.Before.Count; i++)
            {
                string key = i == e.Before.Count - 1 ? "baseline" : "before-" + i.ToString("D2", CultureInfo.InvariantCulture);
                yield return new KeyValuePair<string, RecordedFrame>(key, e.Before[i]);
            }
            for (int i = 0; i < e.After.Count; i++)
                yield return new KeyValuePair<string, RecordedFrame>("after-" + i.ToString("D2", CultureInfo.InvariantCulture), e.After[i]);
        }

        void Save(MarkerEvent e)
        {
            string name = "event-" + e.Number.ToString("D6", CultureInfo.InvariantCulture);
            string final = Path.Combine(runDirectory, name);
            string staging = Path.Combine(runDirectory, "." + name + "." + Guid.NewGuid().ToString("N") + ".partial");
            Directory.CreateDirectory(staging);
            var files = new Dictionary<string, object>();
            var digests = new HashSet<string>();
            var blanks = new List<string>();
            if (e.Before.Count + e.After.Count > 0)
                Directory.CreateDirectory(Path.Combine(staging, "full"));
            using (var sha = SHA256.Create())
            {
                foreach (var pair in NumberFrames(e))
                {
                    RecordedFrame f = pair.Value;
                    string relative = "full/" + pair.Key + ".jpg";
                    File.WriteAllBytes(Path.Combine(staging, relative), f.Jpeg);
                    var entry = new Dictionary<string, object> {
                        {"path", relative}, {"shape", new[] {f.Height, f.Width, 3}},
                        {"offset_ms", Math.Round(((f.Start - e.At) + (f.End - f.Start) * .5) * 1000, 3)},
                        {"capture_ms", Math.Round((f.End - f.Start) * 1000, 3)}
                    };
                    if (f.Telemetry != null) entry["telemetry"] = f.Telemetry;
                    files.Add(pair.Key, entry);
                    digests.Add(BitConverter.ToString(sha.ComputeHash(f.Jpeg)).Replace("-", "").ToLowerInvariant());
                    if (f.Blank) blanks.Add(pair.Key);
                }
            }
            var issues = new List<string>();
            if (e.Reason.Length != 0) issues.Add(e.Reason);
            if (e.Before.Count == 0) issues.Add("missing_baseline");
            if (e.After.Count == 0) issues.Add("missing_post");
            else
            {
                var windows = new bool[3];
                foreach (var f in e.After)
                {
                    double offset = f.Start - e.At;
                    windows[offset < .24 ? 0 : offset < .48 ? 1 : 2] = true;
                }
                if (windows.Contains(false)) issues.Add("sparse_post");
            }
            if (blanks.Count > 0) issues.Add("blank_frame");
            string captureStatus = issues.Count == 0 ? "complete" : "partial";
            string digest = files.Count >= 2 && digests.Count == 1 && blanks.Count == 0 ? digests.Single() : null;
            bool repeated = digest != null && digest == previousStaticDigest && e.At - firstStaticTime >= 3;
            if (digest != previousStaticDigest || e.At < firstStaticTime) firstStaticTime = e.At;
            previousStaticDigest = digest;
            if (repeated) issues.Add("repeated_static_frame");
            string status = issues.Count == 0 ? "complete" : "partial";
            string message = issues.Count == 0 ? "captured" : String.Join(", ", issues);
            var trace = new {
                schema_version = 2, app_version = version, session_kind = "recording", session_id = name,
                started_at = e.Utc.ToUniversalTime().ToString("O", CultureInfo.InvariantCulture),
                status, message, context = e.Context, files, blank_frames = blanks, capture_status = captureStatus,
                image_quality = new {frames = files.Count, unique_frames = digests.Count,
                                     static_frame_sha256 = digest, repeated_across_events = repeated}
            };
            File.WriteAllText(Path.Combine(staging, "trace.json"), new JavaScriptSerializer().Serialize(trace),
                              new UTF8Encoding(false));
            for (int attempt = 0; ; attempt++)
            {
                try { Directory.Move(staging, final); break; }
                catch (IOException exc)
                {
                    int code = exc.HResult & 0xffff;
                    if (attempt == 3 || (code != 32 && code != 5)) throw;
                    Thread.Sleep(50 << attempt);
                }
            }
            report(String.Format("{0}  {1}  {2}  ({3} JPG){4}", name, status, message, files.Count,
                                 MapSummary(e.Context)));
        }

        static string MapSummary(Dictionary<string, object> context)
        {
            object value;
            if (context == null || !context.TryGetValue("telemetry_at_trigger", out value)) return "";
            var snap = value as Dictionary<string, object>;
            if (snap == null || !snap.TryGetValue("status", out value)) return "";
            string status = value as string;
            string map = snap.TryGetValue("map_image_status", out value) ? value as string : status;
            string player = status == "ok" ? "已取得" : snap.TryGetValue("player_status", out value)
                ? Convert.ToString(value) : status;
            return "  8111 点标时底图 " + (map == "ok" ? "就绪" : map) + " / 本人位置 " + player;
        }
    }
}
