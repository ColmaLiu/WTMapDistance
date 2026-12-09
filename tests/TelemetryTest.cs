// The loopback fixture feeds real HTTP responses through telemetry and trace serialization.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using WTMapRecorder;

internal sealed class TelemetryTest
{
    private sealed class Fixture : IDisposable
    {
        private readonly TcpListener server = new TcpListener(IPAddress.Loopback, 0);
        private readonly byte[] jpeg;
        private readonly Thread thread;
        private readonly bool keepAlive;
        internal readonly List<double> ObjectStarts = new List<double>();
        internal volatile int Connections, ObjectCount;
        internal int DelayNextObjectMs;
        private int generationReads;
        private volatile bool stop;
        internal volatile int Mode, Images;
        internal volatile string ObjectsBody;
        internal int Port { get { return ((IPEndPoint)server.LocalEndpoint).Port; } }

        internal Fixture(bool keepAlive = false)
        {
            this.keepAlive = keepAlive;
            using (var image = new Bitmap(128, 80))
            using (var stream = new MemoryStream())
            {
                using (Graphics g = Graphics.FromImage(image)) g.Clear(Color.SteelBlue);
                image.Save(stream, ImageFormat.Jpeg);
                jpeg = stream.ToArray();
            }
            server.Start();
            thread = new Thread(Serve) { IsBackground = true };
            thread.Start();
        }

        private void Serve()
        {
            while (!stop)
            {
                try
                {
                    using (var client = Accept())
                    using (var stream = client.GetStream())
                    using (var reader = new StreamReader(stream))
                    while (!stop)
                    {
                        string first = reader.ReadLine();
                        if (first == null) break;
                        string path = first.Split(' ')[1];
                        bool identity = false, close = false;
                        string line;
                        while (!string.IsNullOrEmpty(line = reader.ReadLine()))
                        {
                            if (line.Equals("Accept-Encoding: identity", StringComparison.OrdinalIgnoreCase)) identity = true;
                            if (line.Equals("Connection: close", StringComparison.OrdinalIgnoreCase)) close = true;
                        }
                        byte[] body;
                        bool closeDelimited = false;
                        bool truncate = false;
                        if (path == "/map_info.json")
                        {
                            int gen = Mode == 3 ? 5 + (++generationReads % 2) : Mode == 4 ? 9 : 1;
                            string info = "{\"valid\":true,\"map_generation\":" + gen
                                + ",\"map_min\":[-1200,-1400],\"map_max\":[1200,1400],\"grid_steps\":[100,125]}";
                            body = Encoding.UTF8.GetBytes(Mode == 2 ? "{\"valid\":false}" : info);
                        }
                        else if (path == "/map_obj.json")
                        {
                            ObjectStarts.Add(Now());
                            ObjectCount = ObjectStarts.Count;
                            int delay = Interlocked.Exchange(ref DelayNextObjectMs, 0);
                            if (delay > 0) Thread.Sleep(delay);
                            string self = "{\"icon\":\"PLAYER\",\"x\":0.25,\"y\":0.5,\"name\":\"do-not-record\"}";
                            string objects = Mode == 1 ? "[" + self + "," + self + "]" : "[" + self + "]";
                            if (Mode == 5) objects = "{";
                            if (Mode == 6) objects = "{}";
                            if (Mode == 7) objects = "{\"objects\":" + objects + "}";
                            if (Mode == 8) objects = "{\"valid\":false,\"objects\":" + objects + "}";
                            if (Mode == 9) { objects = "null"; truncate = true; }
                            if (Mode == 10 && (!identity || close)) objects = "";
                            if (Mode == 11) objects = "";
                            string overrideBody = ObjectsBody;
                            if (overrideBody != null) { objects = overrideBody; closeDelimited = true; }
                            body = Encoding.UTF8.GetBytes(objects);
                        }
                        else if (path == "/map.img?gen=1" || path == "/map.img?gen=9")
                        {
                            ++Images;
                            body = Mode == 4 ? new byte[] { 1, 2, 3 } : jpeg;
                        }
                        else throw new Exception("unexpected request: " + path);
                        string length = closeDelimited ? "" : "Content-Length: " + (body.Length + (truncate ? 1 : 0)) + "\r\n";
                        bool disconnect = !keepAlive || close || closeDelimited || truncate || Mode == 12;
                        byte[] header = Encoding.ASCII.GetBytes("HTTP/1.1 200 OK\r\n" + length +
                            (disconnect ? "Connection: close\r\n" : "") + "\r\n");
                        stream.Write(header, 0, header.Length);
                        stream.Write(body, 0, body.Length);
                        if (disconnect) break;
                    }
                }
                catch (SocketException) { if (!stop) throw; }
                catch (IOException) { if (stop) return; }
            }
        }
        private TcpClient Accept()
        {
            var client = server.AcceptTcpClient();
            client.NoDelay = true;
            ++Connections;
            return client;
        }
        public void Dispose() { stop = true; server.Stop(); thread.Join(); }
    }

    private static double Now() { return Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency; }
    private static Dictionary<string, object> Wait(Telemetry source, string status, string imageStatus,
                                                    Func<Dictionary<string, object>, bool> matches = null)
    {
        var timeout = Stopwatch.StartNew();
        Dictionary<string, object> sample;
        do
        {
            sample = source.Snapshot(Now());
            if ((string)sample["status"] == status && (imageStatus == null ||
                sample.ContainsKey("map_image_status") && (string)sample["map_image_status"] == imageStatus) &&
                (matches == null || matches(sample))) return sample;
            Thread.Sleep(20);
        } while (timeout.ElapsedMilliseconds < 6000);
        throw new Exception("Expected " + status + "/" + imageStatus + ", got " + new JavaScriptSerializer().Serialize(sample));
    }

    private static void Check(bool result) { if (!result) throw new Exception("Telemetry assertion failed"); }

    private static void CheckResponseTraces(Fixture fixture, Telemetry source, string dir)
    {
        var cases = new[] {
            new { Body = "", Kind = "empty", Status = "no_player" },
            new { Body = " \t\r\n", Kind = "whitespace", Status = "no_player" },
            new { Body = "null", Kind = "json_null", Status = "no_player" },
            new { Body = "\uFEFF \tnull\r\n", Kind = "json_null", Status = "no_player" },
            new { Body = "[]", Kind = "other", Status = "no_player" },
            new { Body = "\"null\"", Kind = "other", Status = "no_player" },
            new { Body = "[{\"icon\":\"Player\",\"x\":0.1,\"y\":0.2,\"name\":\"示例玩家\"}]", Kind = "other", Status = "ok" }
        };
        var json = new JavaScriptSerializer();
        fixture.Mode = 0;
        for (int i = 0; i < cases.Length; i++)
        {
            var item = cases[i];
            fixture.ObjectsBody = item.Body;
            int bytes = Encoding.UTF8.GetByteCount(item.Body);
            var sample = Wait(source, item.Status, "ok", s =>
                object.Equals(s["objects_body_kind"], item.Kind) && object.Equals(s["objects_response_bytes"], bytes));
            string run = Path.Combine(dir, "response-" + i);
            using (var recorder = new EventRecorder(run, "test", delegate { }))
            {
                recorder.Mark(1, DateTime.UtcNow, new Dictionary<string, object> {{"telemetry_at_trigger", sample}});
                recorder.Frame(RecordedFrame.Encode(new byte[16], 2, 2, 8, 1.1, 1.1, sample));
                recorder.Advance(2);
            }
            string trace = File.ReadAllText(Path.Combine(run, "event-000001", "trace.json"));
            var root = json.Deserialize<Dictionary<string, object>>(trace);
            var context = (Dictionary<string, object>)root["context"];
            var files = (Dictionary<string, object>)root["files"];
            var frame = (Dictionary<string, object>)files["after-00"];
            foreach (Dictionary<string, object> saved in new[] {context["telemetry_at_trigger"], frame["telemetry"]})
                Check(object.Equals(saved["objects_response_bytes"], bytes) && object.Equals(saved["objects_body_kind"], item.Kind) &&
                      saved["objects_content_length"] == null && Equals(saved["objects_request_profile"], "pooled") &&
                      Convert.ToDouble(saved["objects_poll_interval_ms"]) > 0);
        }
        fixture.ObjectsBody = null;
        fixture.Mode = 9;
        var partial = Wait(source, "no_player", "ok", s => object.Equals(s["objects_body_kind"], "read_error"));
        Check(object.Equals(partial["objects_response_bytes"], 4));
        Console.WriteLine("Verified response byte counts and kinds in trigger and frame trace.json snapshots, including close-delimited bodies and a truncated read.");
    }

    private static void CheckRequestProfiles(Fixture fixture, Telemetry source)
    {
        fixture.Mode = 10;
        var empty = Wait(source, "no_player", "ok", s =>
            object.Equals(s["objects_body_kind"], "empty") && object.Equals(s["objects_request_profile"], "close"));
        Check((long)empty["objects_content_length"] == 0 && empty["player_xy"] == null);
        var found = Wait(source, "ok", "ok", s => object.Equals(s["objects_request_profile"], "identity"));
        Check(((double[])found["player_xy"])[0] == .25 && (long)found["objects_content_length"] == (int)found["objects_response_bytes"]);
        Check(object.Equals(found["map_image_sha256"], empty["map_image_sha256"]));
        fixture.ObjectsBody = "";
        foreach (string profile in new[] {"identity", "close"})
        {
            var unavailable = Wait(source, "no_player", "ok", s => object.Equals(s["objects_request_profile"], profile));
            Check(unavailable["player_xy"] == null && object.Equals(unavailable["objects_response_bytes"], 0));
        }
        fixture.ObjectsBody = null;
        Console.WriteLine("Verified player recovery on an identity-sensitive fixture and fresh no-player snapshots on both empty request profiles.");
    }
    private static void CheckPooledPolling(string dir)
    {
        using (var fixture = new Fixture(keepAlive: true))
        {
            var notices = new List<string>();
            int first;
            using (var source = new Telemetry(dir, fixture.Port, notices.Add))
            {
                fixture.Mode = 11;
                source.Start();
                var empty = Wait(source, "no_player", "ok");
                Check(Equals(empty["objects_request_profile"], "pooled") && Equals(empty["objects_content_length"], 0L)
                      && Equals(empty["player_status"], "empty_body") && empty["player_xy"] == null
                      && !empty.ContainsKey("objects_shape"));
                first = fixture.ObjectCount;
                Wait(source, "no_player", "ok", s => fixture.ObjectCount >= first + 17);
                Check(fixture.Connections == 1 && fixture.Images == 1);
                Interlocked.Exchange(ref fixture.DelayNextObjectMs, 230);
                Wait(source, "no_player", "ok", s => Convert.ToDouble(s["objects_poll_interval_ms"]) >= 230);
                fixture.Mode = 12; // The server publishes a player but closes its socket.
                var valid = Wait(source, "ok", "ok", s => fixture.Connections >= 2);
                Check(((double[])valid["player_xy"])[0] == .25 && Equals(valid["objects_request_profile"], "pooled"));
                fixture.Mode = 11;
                Check(Wait(source, "no_player", "ok")["player_xy"] == null);
                fixture.Mode = 3;
                Check(!Wait(source, "map_changed", null).ContainsKey("player_xy"));
                fixture.Mode = 0;
                Wait(source, "ok", "ok");
                CheckResponseTraces(fixture, source, dir);
            }
            double hz = 16 / (fixture.ObjectStarts[first + 16] - fixture.ObjectStarts[first]);
            Check(hz >= 7.5 && hz <= 8.5);
            Check(notices[0].Contains("0 字节") && notices[1].Contains("x=0.250000  y=0.500000"));
            Console.WriteLine("Measured {0:F2} object GETs/s over 16 intervals on one TCP connection; verified reconnect, empty-body and map-change recovery.", hz);
        }
    }

    public static void Main()
    {
        string dir = Path.Combine(Path.GetTempPath(), "wtmd-telemetry-" + Guid.NewGuid().ToString("N"));
        try
        {
            CheckPooledPolling(dir);
            using (var fixture = new Fixture())
            using (var source = new Telemetry(dir, fixture.Port, pooled: false))
            {
                double before = Now();
                fixture.Mode = 6;
                source.Start();
                var missing = Wait(source, "no_player", "ok");
                Check((string)missing["player_status"] == "bad_objects" && (string)missing["objects_shape"] == "object");
                Check(missing["player_xy"] == null && missing.ContainsKey("map") && fixture.Images == 1);
                string firstHash = (string)missing["map_image_sha256"];
                Check(File.Exists(Path.Combine(dir, "maps", firstHash + ".png")));
                fixture.Mode = 7;
                var sample = Wait(source, "ok", "ok");
                Check((string)sample["objects_shape"] == "object.objects" && (string)sample["map_image_sha256"] == firstHash);
                fixture.Mode = 8;
                Check((string)Wait(source, "no_player", "ok")["player_status"] == "objects_unavailable");
                fixture.Mode = 0;
                sample = Wait(source, "ok", "ok");
                var info = (Dictionary<string, object>)sample["map"];
                Check((int)info["map_generation"] == 1 && ((double[])info["grid_steps"])[1] == 125);
                Check(((double[])sample["player_xy"])[0] == .25);
                Check(!new JavaScriptSerializer().Serialize(sample).Contains("do-not-record"));
                Check((string)source.Snapshot(before)["status"] == "pending");
                Check((string)source.Snapshot(Now() + 3)["status"] == "stale");
                string hash = (string)sample["map_image_sha256"];
                string png = Path.Combine(dir, "maps", hash + ".png");
                using (var sha = SHA256.Create())
                    Check(BitConverter.ToString(sha.ComputeHash(File.ReadAllBytes(png))).Replace("-", "").ToLowerInvariant() == hash);
                using (Image image = Image.FromFile(png))
                    Check(image.Width == 128 && image.Height == 80 && image.RawFormat.Guid == ImageFormat.Png.Guid);
                CheckRequestProfiles(fixture, source);
                fixture.Mode = 1;
                Check(Wait(source, "no_player", "ok")["player_xy"] == null && fixture.Images == 1);
                fixture.Mode = 2;
                Wait(source, "no_active_map", null);
                fixture.Mode = 3;
                Wait(source, "map_changed", null);
                fixture.Mode = 4;
                Check(Wait(source, "ok", "invalid_image")["map_image_sha256"] == null);
                fixture.Mode = 5;
                Check((string)Wait(source, "no_player", "ok")["player_status"] == "bad_json");
            }
            Console.WriteLine("8111 telemetry, stale/future rejection, map changes, invalid data, JPEG-to-PNG and SHA-256 passed.");
        }
        finally { if (Directory.Exists(dir)) Directory.Delete(dir, true); }
    }
}
