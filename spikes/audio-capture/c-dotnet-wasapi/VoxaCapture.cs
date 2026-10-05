// VoxaCapture: records microphone + system audio into two time-aligned WAVs.
// Plain WASAPI via COM interop, C# 5, builds with the csc.exe that ships with
// .NET Framework 4.x on every Windows 10/11 machine (no SDK, no NuGet).
//
//   VoxaCapture.exe --out DIR [--duration S] [--loopback default|NAME] [--pid PID]
//
// --pid switches the second track to process loopback (Windows 10 2004+):
// only audio rendered by that process tree is captured.
// Stops after --duration seconds or when a line is read from stdin.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace VoxaCapture
{
    // ---------------------------------------------------------------- COM
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class MMDeviceEnumeratorCom { }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator
    {
        int EnumAudioEndpoints(int dataFlow, int stateMask, out IMMDeviceCollection devices);
        int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
    }

    [ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceCollection
    {
        int GetCount(out int count);
        int Item(int index, out IMMDevice device);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice
    {
        int Activate(ref Guid iid, int clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object iface);
        int OpenPropertyStore(int access, out IPropertyStore store);
        int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PropertyKey { public Guid fmtid; public int pid; }

    [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        int GetCount(out int count);
        int GetAt(int index, out PropertyKey key);
        int GetValue(ref PropertyKey key, IntPtr pv); // pv: PROPVARIANT* (24 bytes)
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioClient
    {
        int Initialize(int shareMode, int streamFlags, long bufferDuration, long periodicity, IntPtr format, IntPtr sessionGuid);
        int GetBufferSize(out uint frames);
        int GetStreamLatency(out long latency);
        int GetCurrentPadding(out uint padding);
        int IsFormatSupported(int shareMode, IntPtr format, out IntPtr closest);
        int GetMixFormat(out IntPtr format);
        int GetDevicePeriod(out long defaultPeriod, out long minimumPeriod);
        int Start();
        int Stop();
        int Reset();
        int SetEventHandle(IntPtr handle);
        int GetService(ref Guid iid, [MarshalAs(UnmanagedType.IUnknown)] out object service);
    }

    [ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioCaptureClient
    {
        int GetBuffer(out IntPtr data, out uint frames, out uint flags, out ulong devicePosition, out ulong qpcPosition);
        int ReleaseBuffer(uint frames);
        int GetNextPacketSize(out uint frames);
    }

    // Process loopback activation (mmdevapi!ActivateAudioInterfaceAsync)
    [ComImport, Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IActivateAudioInterfaceAsyncOperation
    {
        int GetActivateResult(out int activateResult, [MarshalAs(UnmanagedType.IUnknown)] out object activatedInterface);
    }

    [ComImport, Guid("41D949AB-9862-444A-80F6-C261334DA5EB"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IActivateAudioInterfaceCompletionHandler
    {
        int ActivateCompleted(IActivateAudioInterfaceAsyncOperation operation);
    }

    [ComImport, Guid("94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAgileObject { }

    class ActivationHandler : IActivateAudioInterfaceCompletionHandler, IAgileObject
    {
        public readonly ManualResetEvent Done = new ManualResetEvent(false);
        public int Result;
        public object Client;
        public int ActivateCompleted(IActivateAudioInterfaceAsyncOperation operation)
        {
            operation.GetActivateResult(out Result, out Client);
            Done.Set();
            return 0;
        }
    }

    static class Native
    {
        [DllImport("Mmdevapi.dll", ExactSpelling = true)]
        public static extern int ActivateAudioInterfaceAsync([MarshalAs(UnmanagedType.LPWStr)] string path,
            ref Guid riid, IntPtr activationParams, IActivateAudioInterfaceCompletionHandler handler,
            out IActivateAudioInterfaceAsyncOperation operation);

        [DllImport("ole32.dll")]
        public static extern int PropVariantClear(IntPtr pv);
    }

    // -------------------------------------------------------------- Clock
    static class Clock
    {
        public static double Now() { return Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency; }
    }

    // --------------------------------------------------------- TrackWriter
    // Same timeline logic as common/trackwriter.py: sample index = (ts - t0) * rate,
    // exact re-sync on first packet / after a delivery gap or a discontinuity flag,
    // tolerance while flowing: 200 ms for endpoint streams (their QPC stamps can
    // step by ~40 ms without any sample loss, measured with a C920), 5 ms for
    // process loopback (its stamps show real 9-30 ms holes, no device position),
    // never drop data, header patched every second, mono 16-bit PCM.
    class TrackWriter
    {
        readonly FileStream f;
        public readonly int Rate;
        readonly double t0;
        readonly long tolFrames, preciseTolFrames;
        const double ResumeGap = 0.1;
        double nextTs = double.NaN;
        double lastHeader;
        public long Frames, Packets, CapturedFrames, Pads, PaddedFrames, AheadMax;
        public long Discontinuities, SilentFlags, TimestampErrors;
        public double LastPacketWall = double.NaN;
        public readonly List<double[]> RateSamples = new List<double[]>();
        double lastRateSample;
        public readonly List<double> TsMinusArrival = new List<double>();
        public readonly List<string> PadLog = new List<string>();

        public TrackWriter(string path, int rate, double t0)
        {
            Rate = rate; this.t0 = t0; tolFrames = (long)(0.2 * rate); preciseTolFrames = (long)(0.005 * rate);
            f = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.Read, 1 << 16);
            WriteHeader();
            lastHeader = Clock.Now();
        }

        void WriteHeader()
        {
            long pos = f.Position;
            f.Position = 0;
            var h = new BinaryWriter(f, Encoding.ASCII, true);
            uint data = (uint)(Frames * 2);
            h.Write(Encoding.ASCII.GetBytes("RIFF")); h.Write(36 + data); h.Write(Encoding.ASCII.GetBytes("WAVE"));
            h.Write(Encoding.ASCII.GetBytes("fmt ")); h.Write(16); h.Write((short)1); h.Write((short)1);
            h.Write(Rate); h.Write(Rate * 2); h.Write((short)2); h.Write((short)16);
            h.Write(Encoding.ASCII.GetBytes("data")); h.Write(data);
            h.Flush();
            if (pos > 0) f.Position = pos;
            f.Flush(); // to the OS cache: survives a process kill
        }

        static readonly byte[] zeros = new byte[48000 * 2];
        void Pad(long n)
        {
            if (n <= 0) return;
            long left = n;
            while (left > 0) { int k = (int)Math.Min(left, zeros.Length / 2); f.Write(zeros, 0, k * 2); left -= k; }
            if (PadLog.Count < 200)
                PadLog.Add(string.Format(CultureInfo.InvariantCulture, "[{0:F3}, {1:F2}]", Frames / (double)Rate, 1000.0 * n / Rate));
            Frames += n; Pads++; PaddedFrames += n;
        }

        public void WritePacket(double ts, short[] mono, int count, double arrival, bool tight, bool discontinuity)
        {
            long target = (long)Math.Round((ts - t0) * Rate);
            long behind = target - Frames;
            bool resumed = double.IsNaN(nextTs) || ts - nextTs > ResumeGap || discontinuity;
            if (behind > (resumed ? 0 : tight ? preciseTolFrames : tolFrames)) Pad(behind);
            else if (-behind > AheadMax) AheadMax = -behind;
            var buf = new byte[count * 2];
            Buffer.BlockCopy(mono, 0, buf, 0, count * 2);
            f.Write(buf, 0, buf.Length);
            Frames += count; Packets++; CapturedFrames += count;
            nextTs = ts + count / (double)Rate;
            LastPacketWall = arrival;
            if (TsMinusArrival.Count < 5000) TsMinusArrival.Add(arrival - ts);
            if (ts - lastRateSample >= 1.0) { RateSamples.Add(new double[] { ts, CapturedFrames }); lastRateSample = ts; }
            MaybeHeader();
        }

        public void PadUntil(double t)
        {
            long target = (long)Math.Round((t - t0) * Rate);
            if (target > Frames) Pad(target - Frames);
            MaybeHeader();
        }

        void MaybeHeader()
        {
            double now = Clock.Now();
            if (now - lastHeader >= 1.0) { WriteHeader(); lastHeader = now; }
        }

        public void Close() { WriteHeader(); f.Flush(true); f.Dispose(); }

        public string StatsJson()
        {
            double ppm = double.NaN;
            if (RateSamples.Count >= 10)
            {
                // least squares slope of captured frames over QPC time
                double n = RateSamples.Count, sx = 0, sy = 0, sxx = 0, sxy = 0;
                foreach (var s in RateSamples) { sx += s[0]; sy += s[1]; sxx += s[0] * s[0]; sxy += s[0] * s[1]; }
                double slope = (n * sxy - sx * sy) / (n * sxx - sx * sx);
                ppm = (slope / Rate - 1.0) * 1e6;
            }
            var lat = new List<double>(TsMinusArrival); lat.Sort();
            double med = lat.Count > 0 ? lat[lat.Count / 2] : double.NaN;
            return string.Format(CultureInfo.InvariantCulture,
                "{{\"rate\": {0}, \"frames\": {1}, \"seconds\": {2}, \"packets\": {3}, \"captured_seconds\": {4}, " +
                "\"pads\": {5}, \"padded_seconds\": {6}, \"max_ahead_ms\": {7}, \"device_rate_vs_qpc_ppm\": {8}, " +
                "\"discontinuities\": {9}, \"silent_flag_packets\": {10}, \"timestamp_errors\": {11}, \"arrival_minus_devicets_ms_median\": {12}, \"pad_log_s_ms\": [{13}]}}",
                Rate, Frames, Frames / (double)Rate, Packets, CapturedFrames / (double)Rate, Pads, PaddedFrames / (double)Rate,
                1000.0 * AheadMax / Rate, double.IsNaN(ppm) ? "null" : ppm.ToString("R", CultureInfo.InvariantCulture),
                Discontinuities, SilentFlags, TimestampErrors, double.IsNaN(med) ? "null" : (med * 1000).ToString("F2", CultureInfo.InvariantCulture), string.Join(", ", PadLog.ToArray()));
        }
    }

    // ------------------------------------------------------------- Capture
    class Capture
    {
        const int CLSCTX_ALL = 23;
        const int AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
        const int AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000;
        const int AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = unchecked((int)0x80000000);
        const int AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000;

        public string Name, DeviceName;
        public int Rate, Channels, Bits;
        public bool IsFloat;
        IAudioClient client;
        IAudioCaptureClient cap;
        AutoResetEvent evt;
        public TrackWriter Writer;
        public Thread Thread;
        public volatile bool Stop;
        public double StopAt = double.PositiveInfinity;
        public Exception Error;
        public bool TightTolerance; // trust QPC stamps closely (process loopback)
        public StreamWriter Trace; // optional per-packet trace (--trace)

        static Guid IID_IAudioClient = new Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2");
        static Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317");

        static void Check(int hr, string what) { if (hr < 0) throw new COMException(what + " failed", hr); }

        public static string FriendlyName(IMMDevice dev)
        {
            IPropertyStore ps;
            Check(dev.OpenPropertyStore(0, out ps), "OpenPropertyStore");
            var key = new PropertyKey { fmtid = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0"), pid = 14 };
            IntPtr pv = Marshal.AllocCoTaskMem(24);
            for (int i = 0; i < 24; i++) Marshal.WriteByte(pv, i, 0);
            ps.GetValue(ref key, pv);
            string s = Marshal.PtrToStringUni(Marshal.ReadIntPtr(pv, 8));
            Native.PropVariantClear(pv);
            Marshal.FreeCoTaskMem(pv);
            return s;
        }

        public static IMMDevice FindDevice(int flow, string name)
        {
            var en = (IMMDeviceEnumerator)new MMDeviceEnumeratorCom();
            IMMDevice dev;
            if (name == "default") { Check(en.GetDefaultAudioEndpoint(flow, 0, out dev), "GetDefaultAudioEndpoint"); return dev; }
            IMMDeviceCollection col;
            Check(en.EnumAudioEndpoints(flow, 1, out col), "EnumAudioEndpoints");
            int n; col.GetCount(out n);
            for (int i = 0; i < n; i++)
            {
                col.Item(i, out dev);
                if (FriendlyName(dev).IndexOf(name, StringComparison.OrdinalIgnoreCase) >= 0) return dev;
            }
            throw new Exception("device not found: " + name);
        }

        // Endpoint capture (mic: eRender=0/eCapture=1) or endpoint loopback.
        public static Capture OpenEndpoint(string name, IMMDevice dev, bool loopback)
        {
            var c = new Capture { Name = name, DeviceName = FriendlyName(dev) };
            object o;
            Check(dev.Activate(ref IID_IAudioClient, CLSCTX_ALL, IntPtr.Zero, out o), "Activate");
            c.client = (IAudioClient)o;
            IntPtr fmt;
            Check(c.client.GetMixFormat(out fmt), "GetMixFormat");
            c.ParseFormat(fmt);
            // polling (no event) works for capture and loopback alike
            Check(c.client.Initialize(0, loopback ? AUDCLNT_STREAMFLAGS_LOOPBACK : 0, 2000000, 0, fmt, IntPtr.Zero), "Initialize");
            Marshal.FreeCoTaskMem(fmt);
            c.FinishInit();
            return c;
        }

        // Process loopback: only the audio of process tree `pid`.
        public static Capture OpenProcessLoopback(string name, int pid)
        {
            var c = new Capture { Name = name, DeviceName = "process-loopback pid " + pid, TightTolerance = true };
            // AUDIOCLIENT_ACTIVATION_PARAMS { type=1 (PROCESS_LOOPBACK), pid, mode=0 (include tree) }
            IntPtr p = Marshal.AllocHGlobal(12);
            Marshal.WriteInt32(p, 0, 1); Marshal.WriteInt32(p, 4, pid); Marshal.WriteInt32(p, 8, 0);
            // PROPVARIANT { vt=VT_BLOB(65), blob { cbSize=12, pBlobData=p } }
            IntPtr pv = Marshal.AllocHGlobal(24);
            for (int i = 0; i < 24; i++) Marshal.WriteByte(pv, i, 0);
            Marshal.WriteInt16(pv, 0, 65); Marshal.WriteInt32(pv, 8, 12); Marshal.WriteIntPtr(pv, 16, p);
            var h = new ActivationHandler();
            IActivateAudioInterfaceAsyncOperation op;
            Check(Native.ActivateAudioInterfaceAsync("VAD\\Process_Loopback", ref IID_IAudioClient, pv, h, out op), "ActivateAudioInterfaceAsync");
            if (!h.Done.WaitOne(5000)) throw new Exception("process loopback activation timed out");
            Check(h.Result, "process loopback activation");
            c.client = (IAudioClient)h.Client;
            // no mix format for this virtual device: ask for 48 kHz stereo 16-bit
            c.Rate = 48000; c.Channels = 2; c.Bits = 16; c.IsFloat = false;
            IntPtr fmt = Marshal.AllocHGlobal(18);
            Marshal.WriteInt16(fmt, 0, 1); Marshal.WriteInt16(fmt, 2, 2); Marshal.WriteInt32(fmt, 4, 48000);
            Marshal.WriteInt32(fmt, 8, 48000 * 4); Marshal.WriteInt16(fmt, 12, 4); Marshal.WriteInt16(fmt, 14, 16); Marshal.WriteInt16(fmt, 16, 0);
            c.evt = new AutoResetEvent(false);
            Check(c.client.Initialize(0, AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
                2000000, 0, fmt, IntPtr.Zero), "Initialize(process loopback)");
            Check(c.client.SetEventHandle(c.evt.SafeWaitHandle.DangerousGetHandle()), "SetEventHandle");
            Marshal.FreeHGlobal(fmt);
            c.FinishInit();
            return c;
        }

        void ParseFormat(IntPtr fmt)
        {
            int tag = (ushort)Marshal.ReadInt16(fmt, 0);
            Channels = Marshal.ReadInt16(fmt, 2);
            Rate = Marshal.ReadInt32(fmt, 4);
            Bits = Marshal.ReadInt16(fmt, 14);
            if (tag == 0xFFFE) tag = (ushort)Marshal.ReadInt16(fmt, 24); // SubFormat.Data1
            IsFloat = tag == 3;
        }

        void FinishInit()
        {
            object o;
            Check(client.GetService(ref IID_IAudioCaptureClient, out o), "GetService");
            cap = (IAudioCaptureClient)o;
        }

        short[] ToMono(IntPtr data, int frames)
        {
            var mono = new short[frames];
            int ch = Channels;
            if (IsFloat && Bits == 32)
            {
                var tmp = new float[frames * ch];
                Marshal.Copy(data, tmp, 0, tmp.Length);
                for (int i = 0; i < frames; i++)
                {
                    float s = 0; for (int c = 0; c < ch; c++) s += tmp[i * ch + c];
                    s = s / ch * 32767f; mono[i] = (short)Math.Max(-32768f, Math.Min(32767f, s));
                }
            }
            else if (Bits == 16)
            {
                var tmp = new short[frames * ch];
                Marshal.Copy(data, tmp, 0, tmp.Length);
                for (int i = 0; i < frames; i++) { int s = 0; for (int c = 0; c < ch; c++) s += tmp[i * ch + c]; mono[i] = (short)(s / ch); }
            }
            else if (Bits == 32) // 32-bit int PCM
            {
                var tmp = new int[frames * ch];
                Marshal.Copy(data, tmp, 0, tmp.Length);
                for (int i = 0; i < frames; i++) { long s = 0; for (int c = 0; c < ch; c++) s += tmp[i * ch + c]; mono[i] = (short)((s / ch) >> 16); }
            }
            else throw new NotSupportedException("format bits " + Bits);
            return mono;
        }

        public void Run()
        {
            try
            {
                Check(client.Start(), "Start");
                while (!Stop)
                {
                    if (evt != null) evt.WaitOne(20); else Thread.Sleep(10);
                    uint next;
                    Check(cap.GetNextPacketSize(out next), "GetNextPacketSize");
                    while (next > 0)
                    {
                        IntPtr data; uint frames, flags; ulong devPos, qpc;
                        Check(cap.GetBuffer(out data, out frames, out flags, out devPos, out qpc), "GetBuffer");
                        double arrival = Clock.Now();
                        bool precise = (flags & 4) == 0 && qpc != 0;
                        double ts = precise ? qpc * 1e-7 : arrival - frames / (double)Rate;
                        if ((flags & 4) != 0) Writer.TimestampErrors++;
                        bool disc = (flags & 1) != 0 && Writer.Packets > 0;
                        if (disc) Writer.Discontinuities++;
                        short[] mono;
                        if ((flags & 2) != 0) { mono = new short[frames]; Writer.SilentFlags++; }
                        else mono = ToMono(data, (int)frames);
                        Check(cap.ReleaseBuffer(frames), "ReleaseBuffer");
                        if (Trace != null) Trace.WriteLine(string.Format(CultureInfo.InvariantCulture, "{0:R},{1:R},{2},{3},{4}", qpc * 1e-7, arrival, frames, flags, devPos));
                        if (ts < StopAt) Writer.WritePacket(ts, mono, (int)frames, arrival, precise && TightTolerance, disc && precise);
                        Check(cap.GetNextPacketSize(out next), "GetNextPacketSize");
                    }
                    double now = Clock.Now();
                    double last = double.IsNaN(Writer.LastPacketWall) ? 0 : Writer.LastPacketWall;
                    if (now - last > 0.3) Writer.PadUntil(Math.Min(now - 0.2, StopAt));
                }
                client.Stop();
            }
            catch (Exception e) { Error = e; }
        }
    }

    static class Program
    {
        static int Main(string[] args)
        {
            string outDir = null, lbName = "default", micName = "default";
            double duration = 0; int pid = 0; bool trace = false;
            for (int i = 0; i < args.Length; i++)
            {
                switch (args[i])
                {
                    case "--out": outDir = args[++i]; break;
                    case "--duration": duration = double.Parse(args[++i], CultureInfo.InvariantCulture); break;
                    case "--loopback": lbName = args[++i]; break;
                    case "--mic": micName = args[++i]; break;
                    case "--pid": pid = int.Parse(args[++i]); break;
                    case "--trace": trace = true; break;
                }
            }
            if (outDir == null) { Console.Error.WriteLine("--out DIR required"); return 2; }
            Directory.CreateDirectory(outDir);

            var mic = Capture.OpenEndpoint("mic", Capture.FindDevice(1, micName), false);
            var lb = pid != 0 ? Capture.OpenProcessLoopback("loopback", pid)
                              : Capture.OpenEndpoint("loopback", Capture.FindDevice(0, lbName), true);
            var caps = new[] { mic, lb };
            double t0 = Clock.Now();
            foreach (var c in caps)
            {
                c.Writer = new TrackWriter(Path.Combine(outDir, c.Name + ".wav"), c.Rate, t0);
                if (trace) c.Trace = new StreamWriter(Path.Combine(outDir, c.Name + "_trace.csv"));
            }
            WriteMeta(outDir, t0, caps, null);
            foreach (var c in caps) { var cc = c; c.Thread = new Thread(cc.Run) { IsBackground = true }; c.Thread.Start(); }

            if (duration > 0) Thread.Sleep(TimeSpan.FromSeconds(duration)); else Console.In.ReadLine();
            double tStop = Clock.Now();
            foreach (var c in caps) { c.StopAt = tStop; c.Stop = true; }
            foreach (var c in caps) c.Thread.Join(5000);
            foreach (var c in caps) { c.Writer.PadUntil(tStop); c.Writer.Close(); if (c.Trace != null) c.Trace.Close(); }
            WriteMeta(outDir, t0, caps, tStop);
            foreach (var c in caps) if (c.Error != null) { Console.Error.WriteLine(c.Name + ": " + c.Error); return 1; }
            return 0;
        }

        static void WriteMeta(string dir, double t0, Capture[] caps, double? tStop)
        {
            var inv = CultureInfo.InvariantCulture;
            var sb = new StringBuilder();
            sb.Append("{\"candidate\": \"C-dotnet-wasapi\", \"t0_qpc\": ").Append(t0.ToString("R", inv));
            sb.Append(", \"devices\": {");
            for (int i = 0; i < caps.Length; i++)
            {
                var c = caps[i];
                if (i > 0) sb.Append(", ");
                sb.AppendFormat(inv, "\"{0}\": {{\"name\": \"{1}\", \"rate\": {2}, \"channels\": {3}, \"bits\": {4}, \"float\": {5}}}",
                    c.Name, c.DeviceName.Replace("\"", "'"), c.Rate, c.Channels, c.Bits, c.IsFloat ? "true" : "false");
            }
            sb.Append("}");
            if (tStop.HasValue)
            {
                sb.AppendFormat(inv, ", \"t_stop_qpc\": {0}, \"wall_seconds\": {1}, \"tracks\": {{", tStop.Value.ToString("R", inv), (tStop.Value - t0).ToString("R", inv));
                for (int i = 0; i < caps.Length; i++)
                {
                    if (i > 0) sb.Append(", ");
                    sb.Append("\"").Append(caps[i].Name).Append("\": ").Append(caps[i].Writer.StatsJson());
                }
                sb.Append("}");
            }
            sb.Append("}");
            File.WriteAllText(Path.Combine(dir, "meta.json"), sb.ToString());
        }
    }
}
