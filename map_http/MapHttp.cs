using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Cache;
using System.Net.Sockets;
using System.Text;

internal static class MapHttp
{
    private const int JsonLimit = 512 * 1024;
    private const int ImageLimit = 4 * 1024 * 1024;

    private sealed class Reply
    {
        public string Status = "ok";
        public string Detail = "-";
        public int HttpStatus;
        public long Declared = -1;
        public int Received;
        public byte[] Body;
    }

    private static int LimitFor(string path)
    {
        if (path == "/map_info.json" || path == "/map_obj.json") return JsonLimit;
        if (path == "/map.img") return ImageLimit;
        const string prefix = "/map.img?gen=";
        int generation;
        if (path.StartsWith(prefix, StringComparison.Ordinal) &&
            int.TryParse(path.Substring(prefix.Length), NumberStyles.None,
                         CultureInfo.InvariantCulture, out generation)) return ImageLimit;
        return 0;
    }

    private static void RecordHeaders(Reply reply, HttpWebResponse response)
    {
        reply.HttpStatus = (int)response.StatusCode;
        reply.Declared = response.ContentLength;
    }

    private static string ErrorDetail(Exception error)
    {
        var web = error as WebException;
        var detail = web == null ? error.GetType().Name : web.Status.ToString();
        for (Exception cause = error; cause != null; cause = cause.InnerException)
        {
            var socket = cause as SocketException;
            if (socket != null) return detail + "_" + socket.NativeErrorCode.ToString(CultureInfo.InvariantCulture);
        }
        return detail;
    }

    private static Reply Get(string endpoint, string path, int limit, int errorPrefix)
    {
        var reply = new Reply();
        var request = (HttpWebRequest)WebRequest.Create(endpoint + path);
        request.Proxy = null;
        request.AllowAutoRedirect = false;
        request.KeepAlive = true;
        request.CachePolicy = new RequestCachePolicy(RequestCacheLevel.BypassCache);
        request.ConnectionGroupName = "wtmd-map";
        request.Timeout = request.ReadWriteTimeout = 1000;
        request.MaximumResponseHeadersLength = 32;
        var clock = Stopwatch.StartNew();
        var body = new MemoryStream();
        try
        {
            using (var response = (HttpWebResponse)request.GetResponse())
            {
                RecordHeaders(reply, response);
                if (reply.HttpStatus != 200) reply.Status = "http_error";
                else if (reply.Declared > limit) reply.Status = "oversized";
                else
                {
                    using (Stream input = response.GetResponseStream())
                    {
                        var buffer = new byte[32 * 1024];
                        while (true)
                        {
                            if (clock.ElapsedMilliseconds >= 1500) { reply.Status = "timeout"; break; }
                            int n = input.Read(buffer, 0, buffer.Length);
                            if (n == 0) break;
                            reply.Received += n;
                            body.Write(buffer, 0, n);
                            if (reply.Received > limit) { reply.Status = "oversized"; break; }
                        }
                        if (reply.Status == "ok")
                        {
                            if (reply.Declared >= 0 && reply.Declared != reply.Received) reply.Status = "incomplete";
                            else reply.Body = body.ToArray();
                        }
                    }
                }
            }
        }
        catch (WebException ex)
        {
            using (var response = ex.Response as HttpWebResponse)
                if (response != null) RecordHeaders(reply, response);
            reply.Status = ex.Status == WebExceptionStatus.Timeout ? "timeout" :
                           ex.Status == WebExceptionStatus.ProtocolError ? "http_error" : "connection_error";
            reply.Detail = ErrorDetail(ex);
        }
        catch (IOException ex)
        {
            reply.Status = reply.Declared >= 0 && reply.Received < reply.Declared ? "incomplete" : "connection_error";
            reply.Detail = ErrorDetail(ex);
        }
        if (reply.Status != "ok" && errorPrefix > 0 && body.Length > 0)
        {
            // Both sides know the optional debug prefix from the request.
            // No extra HTTP reads are made after a failed transfer.
            int count = Math.Min(errorPrefix, (int)body.Length);
            reply.Body = new byte[count];
            Buffer.BlockCopy(body.GetBuffer(), 0, reply.Body, 0, count);
        }
        body.Dispose();
        return reply;
    }

    public static int Main(string[] args)
    {
        int port = 8111;
        if (args.Length > 1 || (args.Length == 1 &&
            (!int.TryParse(args[0], NumberStyles.None, CultureInfo.InvariantCulture, out port)
             || port < 1 || port > 65535))) return 2;
        string endpoint = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture);
        try
        {
            using (var input = new StreamReader(Console.OpenStandardInput(), Encoding.ASCII))
            using (Stream output = Console.OpenStandardOutput())
            {
                string line;
                while ((line = input.ReadLine()) != null)
                {
                    // Only the parent supplies requests. The body follows the
                    // ASCII reply line as raw bytes, including for map images.
                    string[] fields = line.Split(' ');
                    int limit, errorPrefix = 0;
                    if ((fields.Length != 2 && fields.Length != 3) || !int.TryParse(fields[0], NumberStyles.None,
                            CultureInfo.InvariantCulture, out limit) || limit < 1 || limit > LimitFor(fields[1])) return 2;
                    if (fields.Length == 3 && (!int.TryParse(fields[2], NumberStyles.None, CultureInfo.InvariantCulture,
                            out errorPrefix) || errorPrefix < 0 || errorPrefix > limit)) return 2;
                    Reply result = Get(endpoint, fields[1], limit, errorPrefix);
                    string header = string.Format(CultureInfo.InvariantCulture, "{0} {1} {2} {3} {4}\n",
                        result.Status, result.HttpStatus, result.Declared, result.Received, result.Detail);
                    byte[] bytes = Encoding.ASCII.GetBytes(header);
                    output.Write(bytes, 0, bytes.Length);
                    if (result.Body != null) output.Write(result.Body, 0, result.Body.Length);
                    output.Flush();
                }
            }
        }
        catch (IOException) { return 1; }  // The parent closed its pipe.
        return 0;
    }
}
