using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Cache;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace WTMapRecorder
{
    // All network and map encoding work runs on one worker. The capture thread
    // reads only completed observations whose timestamps precede the frame.
    internal sealed class Telemetry : IDisposable
    {
        private sealed class Unavailable : Exception
        {
            internal Unavailable(string code) : base(code) { }
        }

        private sealed class Observation
        {
            internal double Completed, Observed;
            internal Dictionary<string, object> Payload;
        }

        internal sealed class MapObjects
        {
            internal double[] Player;
            internal string PlayerType;
            internal readonly List<Dictionary<string, object>> Candidates = new List<Dictionary<string, object>>();
        }

        internal sealed class GroundTracker
        {
            private double[] anchor;
            private double anchorTime;

            internal void Clear() { anchor = null; }

            internal string Locate(MapObjects objects, Dictionary<string, object> map, double time, out double[] xy)
            {
                xy = null;
                if (objects == null || objects.Player == null) { Clear(); return "no_player"; }
                if (objects.PlayerType == "ground_model")
                {
                    xy = anchor = objects.Player;
                    anchorTime = time;
                    return "controlled_ground";
                }
                if (objects.PlayerType != "aircraft") { Clear(); return "unknown_vehicle"; }

                double dt = time - anchorTime;
                if (dt < 0 || dt > 1.5) Clear();
                if (objects.Candidates.Count == 0) return "no_candidate";
                if (objects.Candidates.Count > 1) return "ambiguous_candidates";
                if (anchor == null) return "no_ground_anchor";
                var candidate = objects.Candidates[0];
                double x = (double)candidate["x"], y = (double)candidate["y"];
                var min = (double[])map["map_min"];
                var max = (double[])map["map_max"];
                double dx = (x - anchor[0]) * (max[0] - min[0]);
                double dy = (y - anchor[1]) * (max[1] - min[1]);
                if (Math.Sqrt(dx * dx + dy * dy) > 10 + 45 * dt) return "discontinuous";
                xy = anchor = new double[] { x, y };
                anchorTime = time;
                return "confirmed_candidate";
            }
        }

        private sealed class ObjectsResponse
        {
            internal int BytesRead;
            internal string BodyKind;
            internal long ContentLength;

            internal void Classify(string text)
            {
                if (BytesRead == 0) BodyKind = "empty";
                else if (text.Length > 0 && String.IsNullOrWhiteSpace(text)) BodyKind = "whitespace";
                else if (text.Trim() == "null") BodyKind = "json_null";
            }
        }

        private readonly string mapDirectory, endpoint;
        private readonly GroundTracker ground = new GroundTracker();
        private const double ObjectPeriod = 1.0 / 8;
        private readonly string connectionGroup = Guid.NewGuid().ToString("N");
        private ServicePoint servicePoint;
        private Dictionary<string, object> confirmedMap;
        private double lastObjectStart;
        private readonly Action<string> report;
        private string lastPlayerStatus;
        private readonly object sync = new object();
        private readonly List<Observation> history = new List<Observation>(32);
        private readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 512 * 1024, RecursionLimit = 32 };
        private Thread worker;
        private volatile bool stopping;
        private HttpWebRequest activeRequest;
        private string geometryKey, imageHash, imageStatus = "pending";
        private double retryImageAfter;

        public Telemetry(string runDirectory, Action<string> report = null)
            : this(runDirectory, 8111, report) { }

        // Tests can host an isolated fixture on an ephemeral loopback port.
        internal Telemetry(string runDirectory, int port, Action<string> report = null)
        {
            this.report = report;
            mapDirectory = Path.Combine(runDirectory, "maps");
            endpoint = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture);
        }

        private static double Now() { return Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency; }

        private static Dictionary<string, object> Status(string code)
        {
            return new Dictionary<string, object> {
                { "status", code }, { "player_object_type", null }, { "ground_vehicle_candidates", new object[0] },
                { "ground_vehicle_xy", null }, { "ground_vehicle_status", "no_player" }
            };
        }

        public void Start()
        {
            lock (sync)
            {
                if (stopping) throw new ObjectDisposedException("Telemetry");
                if (worker != null) throw new InvalidOperationException("Telemetry already started.");
                worker = new Thread(Run) { IsBackground = true, Name = "WTMapRecorder 8111" };
                worker.Start();
            }
        }

        public void Dispose()
        {
            HttpWebRequest request;
            Thread thread;
            lock (sync)
            {
                stopping = true;
                request = activeRequest;
                thread = worker;
                Monitor.PulseAll(sync);
            }
            if (request != null) request.Abort();
            if (thread != null) thread.Join();
            if (servicePoint != null) servicePoint.CloseConnectionGroup(connectionGroup);
        }

        public Dictionary<string, object> Snapshot(double monotonicSeconds)
        {
            lock (sync)
            {
                for (int i = history.Count - 1; i >= 0; --i)
                {
                    Observation found = history[i];
                    if (found.Completed > monotonicSeconds) continue;
                    double ageMs = Math.Round(1000 * (monotonicSeconds - found.Observed));
                    var sample = ageMs > 1500 ? Status("stale") : new Dictionary<string, object>(found.Payload);
                    sample["age_ms"] = ageMs;
                    return sample;
                }
                return Status("pending");
            }
        }

        private void Run()
        {
            double next = Now();
            while (!stopping)
            {
                Poll();
                double now = Now();
                if (geometryKey != null)
                {
                    // Anchor to the clock, not the response time. Skip missed
                    // slots after a slow response or map image download.
                    next += ObjectPeriod;
                    if (next < now) next += Math.Ceiling((now - next) / ObjectPeriod) * ObjectPeriod;
                }
                else next = now + 0.4;
                lock (sync)
                {
                    if (!stopping) Monitor.Wait(sync, Math.Max(1, (int)Math.Ceiling((next - Now()) * 1000)));
                }
            }
        }

        private void Poll()
        {
            double observed;
            Dictionary<string, object> sample;
            Dictionary<string, object> info = null;
            var objects = new ObjectsResponse();
            double? intervalMs = null;
            try
            {
                // The preceding poll's final check can bracket this object
                // request too. A mismatch discards the sample and the cache.
                info = confirmedMap ?? MapInfo();
                string key = MapKey(info);
                double begin = Now();
                if (lastObjectStart > 0) intervalMs = Math.Round((begin - lastObjectStart) * 1000, 1);
                lastObjectStart = begin;
                MapObjects entries = null;
                string playerError = null, objectsShape = null;
                try { entries = ReadObjects(GetJson("/map_obj.json", objects), out objectsShape); }
                catch (Unavailable ex) { playerError = ex.Message; }
                double end = Now();
                // Keep the map usable when player data is missing, but never
                // attach either endpoint's response across a map transition.
                var after = MapInfo();
                if (MapKey(after) != key) throw new Unavailable("map_changed");
                if (key != geometryKey) ResetMap(key);
                confirmedMap = after;
                observed = (begin + end) / 2;
                sample = Status(entries == null || entries.Player == null ? "no_player" : "ok");
                sample["map"] = after;
                sample["player_xy"] = entries == null ? null : entries.Player;
                if (entries != null)
                {
                    sample["player_object_type"] = entries.PlayerType;
                    sample["ground_vehicle_candidates"] = entries.Candidates;
                }
                double[] groundXY;
                sample["ground_vehicle_status"] = ground.Locate(entries, after, observed, out groundXY);
                sample["ground_vehicle_xy"] = groundXY;
                if (playerError != null) sample["player_status"] = playerError;
                if (objectsShape != null) sample["objects_shape"] = objectsShape;
                sample["request_ms"] = Math.Round((end - begin) * 1000);
                sample["map_image_sha256"] = imageHash;
                sample["map_image_status"] = imageStatus;
            }
            catch (Unavailable ex)
            {
                ResetMap(null);
                observed = Now();
                sample = Status(ex.Message);
            }
            if (objects.BodyKind != null)
            {
                sample["objects_response_bytes"] = objects.BytesRead;
                sample["objects_body_kind"] = objects.BodyKind;
                sample["objects_request_profile"] = "pooled";
                sample["objects_poll_interval_ms"] = intervalMs;
                sample["objects_content_length"] = objects.ContentLength >= 0 ? (long?)objects.ContentLength : null;
            }
            lock (sync)
            {
                if (stopping) return;
                if (history.Count == 32) history.RemoveAt(0);
                history.Add(new Observation { Completed = Now(), Observed = observed, Payload = sample });
            }
            ReportPlayer(sample);
            if (geometryKey != null && imageHash == null && Now() >= retryImageAfter) UpdateImage(info);
        }

        private void ReportPlayer(Dictionary<string, object> sample)
        {
            if (report == null) return;
            string state = Field(sample, "player_status") as string ?? (string)sample["status"];
            if (state == lastPlayerStatus) return;
            lastPlayerStatus = state;
            var xy = Field(sample, "player_xy") as double[];
            if (xy != null)
                report(String.Format(CultureInfo.InvariantCulture,
                    "8111 已取得本人坐标  x={0:F6}  y={1:F6}", xy[0], xy[1]));
            else if (state == "empty_body")
                report("8111 本人坐标暂缺，/map_obj.json 返回 0 字节。正在继续轮询。");
            else
                report("8111 本人坐标暂缺  " + state);
        }

        private void ResetMap(string key)
        {
            ground.Clear();
            confirmedMap = null;
            geometryKey = key;
            imageHash = null;
            imageStatus = "pending";
            retryImageAfter = 0;
        }

        private byte[] Get(string path, int limit, ObjectsResponse objects = null)
        {
            var request = (HttpWebRequest)WebRequest.Create(endpoint + path);
            request.Proxy = null;
            request.AllowAutoRedirect = false;
            request.KeepAlive = true;
            request.CachePolicy = new RequestCachePolicy(RequestCacheLevel.BypassCache);
            request.ConnectionGroupName = connectionGroup;
            servicePoint = request.ServicePoint;
            request.Timeout = request.ReadWriteTimeout = 1000;
            request.MaximumResponseHeadersLength = 32;
            double deadline = Now() + 1.5;
            lock (sync)
            {
                if (stopping) throw new Unavailable("stopped");
                activeRequest = request;
            }
            try
            {
                using (var response = (HttpWebResponse)request.GetResponse())
                {
                    if (response.StatusCode != HttpStatusCode.OK) throw new Unavailable("http_error");
                    if (objects != null)
                    {
                        objects.BodyKind = "read_error";
                        objects.ContentLength = response.ContentLength;
                    }
                    if (response.ContentLength > limit) throw new Unavailable("oversized");
                    using (Stream input = response.GetResponseStream())
                    using (var output = new MemoryStream())
                    {
                        byte[] block = new byte[32 * 1024];
                        while (true)
                        {
                            if (Now() >= deadline) throw new Unavailable("timeout");
                            int n = input.Read(block, 0, block.Length);
                            if (n == 0) break;
                            if (objects != null) objects.BytesRead += n;
                            if (output.Length + n > limit) throw new Unavailable("oversized");
                            output.Write(block, 0, n);
                        }
                        if (response.ContentLength >= 0 && output.Length != response.ContentLength)
                            throw new Unavailable("incomplete");
                        return output.ToArray();
                    }
                }
            }
            catch (WebException ex)
            {
                if (ex.Response != null) ex.Response.Dispose();
                throw new Unavailable(ex.Status == WebExceptionStatus.ProtocolError ? "http_error" :
                                      ex.Status == WebExceptionStatus.Timeout ? "timeout" : "connection_error");
            }
            catch (IOException) { throw new Unavailable("connection_error"); }
            catch (ObjectDisposedException) { throw new Unavailable("connection_error"); }
            finally
            {
                lock (sync) { activeRequest = null; }
            }
        }

        private object GetJson(string path, ObjectsResponse objects = null)
        {
            byte[] data = Get(path, 512 * 1024, objects);
            if (objects != null) objects.BodyKind = "other";
            try
            {
                string text = new UTF8Encoding(false, true).GetString(data);
                if (objects != null)
                {
                    if (text.Length > 0 && text[0] == '\uFEFF') text = text.Substring(1);
                    objects.Classify(text);
                    if (objects.BodyKind == "empty") throw new Unavailable("empty_body");
                }
                return json.DeserializeObject(text);
            }
            catch (ArgumentException) { throw new Unavailable("bad_json"); }
            catch (InvalidOperationException) { throw new Unavailable("bad_json"); }
            catch (FormatException) { throw new Unavailable("bad_json"); }
            catch (OverflowException) { throw new Unavailable("bad_json"); }
        }

        private static bool Number(object value, out double n)
        {
            n = 0;
            if (!(value is int || value is long || value is decimal || value is double)) return false;
            n = Convert.ToDouble(value, CultureInfo.InvariantCulture);
            return Math.Abs(n) <= 1e12;
        }

        private static object Field(Dictionary<string, object> row, string key)
        {
            object value;
            return row.TryGetValue(key, out value) ? value : null;
        }

        private Dictionary<string, object> MapInfo()
        {
            var raw = GetJson("/map_info.json") as Dictionary<string, object>;
            if (raw == null || !object.Equals(Field(raw, "valid"), true)) throw new Unavailable("no_active_map");
            var result = new Dictionary<string, object>();
            foreach (string key in new[] { "map_min", "map_max", "grid_steps", "grid_size", "grid_zero" })
            {
                var pair = Field(raw, key) as IList;
                double x, y;
                if (pair == null || pair.Count != 2 || !Number(pair[0], out x) || !Number(pair[1], out y)) continue;
                if ((key == "grid_steps" || key == "grid_size") && (x <= 0 || y <= 0)) continue;
                result[key] = new double[] { x, y };
            }
            var lo = Field(result, "map_min") as double[];
            var hi = Field(result, "map_max") as double[];
            if (lo == null || hi == null || lo[0] >= hi[0] || lo[1] >= hi[1]) throw new Unavailable("invalid_geometry");
            foreach (string key in new[] { "hud_type", "map_generation" })
            {
                object value = Field(raw, key);
                if (value is int && (int)value >= 0) result[key] = value;
            }
            return result;
        }

        private string MapKey(Dictionary<string, object> info)
        {
            // Switching from a tank to an aircraft can change only the HUD.
            var mapping = new Dictionary<string, object>(info);
            mapping.Remove("hud_type");
            return json.Serialize(mapping);
        }

        private static bool GroundColor(Dictionary<string, object> item)
        {
            object raw = Field(item, "color");
            if (raw != null)
                return string.Equals((raw as string ?? "").Trim(), "#fac81e", StringComparison.OrdinalIgnoreCase);
            var rgb = Field(item, "color[]") as IList;
            double r, g, b;
            return rgb != null && rgb.Count == 3 && Number(rgb[0], out r) && r == 250 &&
                   Number(rgb[1], out g) && g == 200 && Number(rgb[2], out b) && b == 30;
        }

        internal static MapObjects ReadObjects(object data, out string objectsShape)
        {
            objectsShape = null;
            var list = data as IList;
            if (list == null)
            {
                var envelope = data as Dictionary<string, object>;
                objectsShape = envelope != null ? "object" : data == null ? "null" : data.GetType().Name;
                if (envelope != null && object.Equals(Field(envelope, "valid"), false))
                    throw new Unavailable("objects_unavailable");
                if (envelope != null) list = Field(envelope, "objects") as IList;
                if (list == null) throw new Unavailable("bad_objects");
                objectsShape = "object.objects";
            }
            var result = new MapObjects();
            int players = 0;
            foreach (object entry in list)
            {
                var item = entry as Dictionary<string, object>;
                if (item == null) continue;
                string icon = (Field(item, "icon") as string ?? "").Trim();
                string type = (Field(item, "type") as string ?? "").Trim().ToLowerInvariant();
                double x = 0, y = 0;
                bool valid = Number(Field(item, "x"), out x) && x >= 0 && x <= 1 &&
                             Number(Field(item, "y"), out y) && y >= 0 && y <= 1;
                if (string.Equals(icon, "Player", StringComparison.OrdinalIgnoreCase))
                {
                    players++;
                    if (valid && players == 1)
                    {
                        result.Player = new double[] { x, y };
                        if (type.Length > 0 && type.Length <= 48 &&
                            System.Text.RegularExpressions.Regex.IsMatch(type, @"\A[a-z0-9_]+\z"))
                            result.PlayerType = type;
                    }
                }
                else if (valid && type == "ground_model" && GroundColor(item))
                {
                    result.Candidates.Add(new Dictionary<string, object> {
                        { "type", type }, { "icon", icon }, { "color", "#fac81e" }, { "x", x }, { "y", y }
                    });
                }
            }
            if (players != 1) { result.Player = null; result.PlayerType = null; }
            return result;
        }

        private void UpdateImage(Dictionary<string, object> info)
        {
            try
            {
                object generation = Field(info, "map_generation");
                string path = generation == null ? "/map.img" : "/map.img?gen=" + generation;
                byte[] data = Get(path, 4 * 1024 * 1024);
                Dictionary<string, object> verified;
                try { verified = MapInfo(); }
                catch (Unavailable) { ResetMap(null); throw; }
                if (MapKey(verified) != geometryKey)
                {
                    ResetMap(null);
                    throw new Unavailable("map_changed");
                }
                byte[] png = EncodeMap(data);
                string hash;
                using (var sha = SHA256.Create())
                    hash = BitConverter.ToString(sha.ComputeHash(png)).Replace("-", "").ToLowerInvariant();
                Directory.CreateDirectory(mapDirectory);
                string target = Path.Combine(mapDirectory, hash + ".png");
                if (!File.Exists(target))
                {
                    if (Directory.EnumerateFiles(mapDirectory, "*.png").Take(24).Count() >= 24)
                        throw new Unavailable("cache_limit");
                    string tmp = Path.Combine(mapDirectory, Guid.NewGuid().ToString("N") + ".tmp");
                    try { File.WriteAllBytes(tmp, png); File.Move(tmp, target); }
                    finally { if (File.Exists(tmp)) File.Delete(tmp); }
                }
                imageHash = hash;
                imageStatus = "ok";
            }
            catch (Unavailable ex) { imageStatus = ex.Message; }
            catch (IOException) { imageStatus = "cache_error"; }
            catch (UnauthorizedAccessException) { imageStatus = "cache_error"; }
            retryImageAfter = Now() + 30;
        }

        private static byte[] EncodeMap(byte[] data)
        {
            try
            {
                using (var input = new MemoryStream(data))
                using (Image image = Image.FromStream(input, false, false))
                {
                    if ((image.RawFormat.Guid != ImageFormat.Png.Guid && image.RawFormat.Guid != ImageFormat.Jpeg.Guid)
                        || image.Width < 64 || image.Height < 64 || image.Width > 2048 || image.Height > 2048)
                        throw new Unavailable("unsupported_image");
                    using (var pixels = new Bitmap(image.Width, image.Height, PixelFormat.Format24bppRgb))
                    using (var encoded = new MemoryStream())
                    {
                        using (var canvas = Graphics.FromImage(pixels)) canvas.DrawImageUnscaled(image, 0, 0);
                        pixels.Save(encoded, ImageFormat.Png);
                        return encoded.ToArray();
                    }
                }
            }
            catch (ArgumentException) { throw new Unavailable("invalid_image"); }
            catch (ExternalException) { throw new Unavailable("invalid_image"); }
            catch (OutOfMemoryException) { throw new Unavailable("invalid_image"); }
        }
    }
}
