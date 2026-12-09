// Build this test entry point together with native/Recording.cs.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using WTMapRecorderNative;

internal static class RecordingCheck
{
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();

    static void Expect(bool ok, string message)
    {
        if (!ok) throw new InvalidDataException(message);
    }

    static Dictionary<string, object> Object(object obj) { return (Dictionary<string, object>)obj; }

    static RecordedFrame Solid(double start, double end, bool blank = false)
    {
        const int width = 5, height = 4, stride = 24;
        var pixels = new byte[stride * height];
        for (int y = 0; y < height; y++)
        {
            for (int x = 0; x < width; x++)
            {
                int offset = y * stride + 4 * x;
                pixels[offset + 2] = (byte)(blank ? 0 : 220);
                pixels[offset + 3] = (byte)(x * 10);
            }
            pixels[y * stride + stride - 1] = 255;
        }
        return RecordedFrame.Encode(pixels, width, height, stride, start, end, null);
    }

    static void SelfTest(string folder)
    {
        var now = DateTime.UtcNow;
        var context = new Dictionary<string, object> {{"image_mode", "full"}};
        using (var recorder = new EventRecorder(folder, "test"))
        {
            recorder.Frame(Solid(.90, .91));
            recorder.Frame(Solid(.99, 1.01)); // straddles the delayed first mark
            recorder.Frame(Solid(1.07, 1.08));
            recorder.Mark(1, now, context);
            recorder.Frame(Solid(1.18, 1.22)); // straddles the second mark
            recorder.Frame(Solid(1.26, 1.27));
            recorder.Mark(1.2, now, context);
            recorder.Frame(Solid(1.5, 1.51));
            recorder.Frame(Solid(1.8, 1.81));
            recorder.Advance(2);
            recorder.Reset("window_change");
            recorder.Frame(Solid(4.9, 4.91, true));
            recorder.Mark(5, now, context);
            recorder.Frame(Solid(5.1, 5.11));
            recorder.Reset("focus_lost");
            for (int t = 6; t <= 10; t += 4)
            {
                recorder.Frame(Solid(t - .1, t - .09));
                recorder.Mark(t, now, context);
                foreach (double delta in new[] {.1, .3, .6}) recorder.Frame(Solid(t + delta, t + delta + .01));
                recorder.Advance(t + 1);
            }
        }
        var reports = Directory.GetFiles(folder, "trace.json", SearchOption.AllDirectories)
            .OrderBy(p => p).Select(p => Object(Json.DeserializeObject(File.ReadAllText(p)))).ToArray();
        var first = Object(reports[0]["files"]);
        Expect(first.Count == 2 && (string)reports[0]["message"] == "next_marker, sparse_post", "rapid/delayed mark");
        Expect(Convert.ToDouble(Object(first["after-00"])["offset_ms"]) == 75, "frame chronology");
        Expect((string)reports[1]["status"] == "complete" && Object(reports[1]["files"]).Count == 6, "pre-roll/coverage");
        Expect((string)reports[2]["capture_status"] == "partial" &&
               ((object[])reports[2]["blank_frames"]).SequenceEqual(new object[] {"baseline"}), "blank/padding/alpha");
        Expect((bool)Object(reports[4]["image_quality"])["repeated_across_events"], "repeated static");
        using (var b = new Bitmap(Path.Combine(folder, "event-000001/full/baseline.jpg")))
        {
            var color = b.GetPixel(2, 1);
            Expect(b.Size == new Size(5,4) && color.R > 210 && color.G < 8 && color.B < 8, "JPEG shape and BGRA conversion");
        }
    }

    static RecordedFrame Decode(ZipArchiveEntry entry, Dictionary<string, object> meta, double markerAt)
    {
        using (var stream = entry.Open())
        using (var bytes = new MemoryStream())
        {
            stream.CopyTo(bytes);
            bytes.Position = 0;
            using (var bitmap = new Bitmap(bytes))
            {
                var rect = new Rectangle(0, 0, bitmap.Width, bitmap.Height);
                var data = bitmap.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
                int stride = bitmap.Width * 4;
                var bgra = new byte[checked(stride * bitmap.Height)];
                try
                {
                    for (int y = 0; y < bitmap.Height; y++)
                        Marshal.Copy(IntPtr.Add(data.Scan0, y * data.Stride), bgra, y * stride, stride);
                }
                finally { bitmap.UnlockBits(data); }
                double at = markerAt + Convert.ToDouble(meta["offset_ms"]) / 1000;
                double half = Convert.ToDouble(meta["capture_ms"]) / 2000;
                return RecordedFrame.Encode(bgra, bitmap.Width, bitmap.Height, stride, at - half, at + half,
                    meta.ContainsKey("telemetry") ? Object(meta["telemetry"]) : null);
            }
        }
    }

    static void ImportRun(string archive, string output)
    {
        using (var zip = ZipFile.OpenRead(archive))
        {
            var traces = zip.Entries.Where(item => Regex.IsMatch(item.FullName,
                @"^recordings/[^/]+/event-[0-9]+/trace\.json$")).OrderBy(item => item.FullName).ToList();
            Expect(traces.Count > 0, "archive is missing recordings");
            string sourceRun = traces[0].FullName.Split('/')[1];
            Expect(traces.All(e => e.FullName.Split('/')[1] == sourceRun), "expected one recording batch");
            string maps = Path.Combine(output, "maps");
            Directory.CreateDirectory(maps);
            foreach (var map in zip.Entries.Where(e => e.FullName.StartsWith("recordings/" + sourceRun + "/maps/") &&
                                                       Regex.IsMatch(e.Name, "^[0-9a-f]{64}\\.png$")))
            {
                string path = Path.Combine(maps, map.Name);
                map.ExtractToFile(path);
                using (var sha = SHA256.Create())
                using (var f = File.OpenRead(path))
                    Expect(BitConverter.ToString(sha.ComputeHash(f)).Replace("-", "").ToLowerInvariant()
                           == Path.GetFileNameWithoutExtension(map.Name), "source map hash");
            }
            using (var recorder = new EventRecorder(output, "native-replay-check"))
            {
                int total = 0;
                DateTime? first = null;
                for (int i = 0; i < traces.Count; i++)
                {
                    var entry = traces[i];
                    Dictionary<string, object> trace;
                    using (var reader = new StreamReader(entry.Open()))
                        trace = Object(Json.DeserializeObject(reader.ReadToEnd()));
                    var files = Object(trace["files"]);
                    string source = entry.FullName.Substring(0, entry.FullName.LastIndexOf('/') + 1);
                    var utc = DateTimeOffset.Parse((string)trace["started_at"], CultureInfo.InvariantCulture).UtcDateTime;
                    if (!first.HasValue) first = utc;
                    double at = (utc - first.Value).TotalSeconds + 10;
                    bool marked = false;
                    recorder.Reset("previous_event");
                    foreach (var pair in files.OrderBy(p => Convert.ToDouble(Object(p.Value)["offset_ms"])))
                    {
                        Expect(Regex.IsMatch(pair.Key, "^(before-[0-9]+|baseline|after-[0-9]+)$"), "frame name");
                        if (!marked && pair.Key.StartsWith("after-"))
                        {
                            recorder.Mark(at, utc, Object(trace["context"]));
                            marked = true;
                        }
                        var full = zip.GetEntry(source + "full/" + pair.Key + ".jpg");
                        Expect(full != null, "missing full frame");
                        recorder.Frame(Decode(full, Object(pair.Value), at));
                        total++;
                    }
                    if (!marked) recorder.Mark(at, utc, Object(trace["context"]));
                    recorder.Advance(at + 1);
                }
                Console.WriteLine("Source batch: {0} events, {1} original full images.", traces.Count, total);
            }
        }
    }

    static int Main(string[] args)
    {
        if (args.Length != 2)
        {
            Console.Error.WriteLine("RecordingCheck.exe --self-test|recordings.zip NEW_OUTPUT_DIRECTORY");
            return 2;
        }
        try
        {
            Expect(!Directory.Exists(args[1]), "choose a new output directory");
            if (args[0] == "--self-test") SelfTest(args[1]); else ImportRun(args[0], args[1]);
            return 0;
        }
        catch (Exception exc) { Console.Error.WriteLine(exc); return 1; }
    }
}
