// VoxaCapture: records a Besprechung as two tracks (Eigene Spur = microphone,
// Gegenueber-Spur = app or playback device) into sectioned mono WAV files.
// Plain WASAPI via COM interop, C# 5, built with the csc.exe of .NET Framework 4.x.
//
//   VoxaCapture.exe record --out DIR --gegenueber app --pid PID [--mic ID|default] [--section-seconds N] [--aec on|off]
//   VoxaCapture.exe record --out DIR --gegenueber device [--device ID|default] [--mic ID|default] [--section-seconds N] [--aec on|off]
//   VoxaCapture.exe devices
//   VoxaCapture.exe repair FILE [FILE ...]
//
// stdout carries only JSON lines (see README.md), diagnostics go to stderr.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace VoxaCapture
{
    // ------------------------------------------------------------- JSON
    class JObj : IEnumerable
    {
        readonly List<KeyValuePair<string, object>> items = new List<KeyValuePair<string, object>>();
        public void Add(string key, object value) { items.Add(new KeyValuePair<string, object>(key, value)); }
        public IEnumerator GetEnumerator() { return items.GetEnumerator(); }

        public override string ToString() { var sb = new StringBuilder(); Write(sb, this); return sb.ToString(); }

        static void Write(StringBuilder sb, object v)
        {
            var inv = CultureInfo.InvariantCulture;
            if (v == null) sb.Append("null");
            else if (v is string) Str(sb, (string)v);
            else if (v is bool) sb.Append((bool)v ? "true" : "false");
            else if (v is int || v is long || v is uint) sb.Append(Convert.ToString(v, inv));
            else if (v is double)
            {
                double d = (double)v;
                if (double.IsNaN(d) || double.IsInfinity(d)) sb.Append("null");
                else sb.Append(d.ToString("0.0#####", inv));
            }
            else if (v is JObj)
            {
                sb.Append('{');
                bool first = true;
                foreach (KeyValuePair<string, object> kv in (JObj)v)
                {
                    if (!first) sb.Append(", ");
                    first = false;
                    Str(sb, kv.Key); sb.Append(": "); Write(sb, kv.Value);
                }
                sb.Append('}');
            }
            else if (v is IEnumerable)
            {
                sb.Append('[');
                bool first = true;
                foreach (object o in (IEnumerable)v) { if (!first) sb.Append(", "); first = false; Write(sb, o); }
                sb.Append(']');
            }
            else Str(sb, v.ToString());
        }

        static void Str(StringBuilder sb, string s)
        {
            sb.Append('"');
            foreach (char c in s)
            {
                if (c == '"') sb.Append("\\\"");
                else if (c == '\\') sb.Append("\\\\");
                else if (c < 0x20) sb.AppendFormat(CultureInfo.InvariantCulture, "\\u{0:x4}", (int)c);
                else sb.Append(c);
            }
            sb.Append('"');
        }
    }

    // One JSON object per line on stdout, flushed, from any thread.
    static class Events
    {
        static readonly object gate = new object();
        static readonly StreamWriter stdout = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\n" };

        public static void Emit(JObj o) { lock (gate) stdout.WriteLine(o.ToString()); }

        public static void Error(string code, string message, bool fatal, string track, int hresult)
        {
            message = Regex.Replace(message, @"\s*[\r\n]+\s*", " ").Trim(); // .NET messages end with CRLF
            var o = new JObj { { "event", "fehler" }, { "code", code }, { "message", message }, { "fatal", fatal } };
            if (track != null) o.Add("track", track);
            if (hresult != 0) o.Add("hresult", "0x" + hresult.ToString("X8"));
            Emit(o);
            Console.Error.WriteLine("VoxaCapture: " + code + ": " + message);
        }
    }

    class UsageException : Exception { public UsageException(string m) : base(m) { } }

    static class Program
    {
        public const int ExitOk = 0, ExitInternal = 1, ExitUsage = 2, ExitDevice = 3, ExitIo = 4, ExitBadWav = 5;
        public static double T0;

        [MTAThread]
        static int Main(string[] args)
        {
            try
            {
                if (args.Length == 0) throw new UsageException("missing command: record, devices or repair");
                switch (args[0])
                {
                    case "record": return Record(args);
                    case "devices": return Devices();
                    case "repair": return Repair(args);
                    default: throw new UsageException("unknown command: " + args[0]);
                }
            }
            catch (UsageException e) { Events.Error("argumente", e.Message, true, null, 0); return ExitUsage; }
            catch (Exception e)
            {
                Events.Error("intern", e.Message, true, null, e is COMException ? ((COMException)e).ErrorCode : 0);
                Console.Error.WriteLine(e);
                return ExitInternal;
            }
        }

        // ------------------------------------------------------------ record
        static int Record(string[] args)
        {
            string outDir = null, mic = "default", source = null, device = null, pidText = null;
            double sectionSeconds = 60;
            bool aecOn = true;
            for (int i = 1; i < args.Length; i++)
            {
                string a = args[i];
                if (!a.StartsWith("--")) throw new UsageException("unexpected argument: " + a);
                if (i + 1 >= args.Length) throw new UsageException("missing value for " + a);
                string v = args[++i];
                switch (a)
                {
                    case "--out": outDir = v; break;
                    case "--mic": mic = v; break;
                    case "--gegenueber": source = v; break;
                    case "--device": device = v; break;
                    case "--pid": pidText = v; break;
                    case "--section-seconds":
                        if (!double.TryParse(v, NumberStyles.Float, CultureInfo.InvariantCulture, out sectionSeconds)
                            || double.IsNaN(sectionSeconds) || double.IsInfinity(sectionSeconds) || sectionSeconds < 0
                            || (sectionSeconds > 0 && sectionSeconds < 1))
                            throw new UsageException("--section-seconds needs 0 or a number >= 1, got: " + v);
                        break;
                    case "--aec":
                        if (v != "on" && v != "off") throw new UsageException("--aec must be on or off, got: " + v);
                        aecOn = v == "on";
                        break;
                    default: throw new UsageException("unknown option: " + a);
                }
            }
            if (outDir == null) throw new UsageException("--out DIR is required");
            if (source == null) throw new UsageException("--gegenueber app|device is required");
            int pid = 0;
            if (source == "app")
            {
                if (pidText == null) throw new UsageException("--gegenueber app needs --pid PID");
                if (device != null) throw new UsageException("--device is only valid with --gegenueber device");
                if (!int.TryParse(pidText, NumberStyles.None, CultureInfo.InvariantCulture, out pid) || pid <= 0)
                    throw new UsageException("--pid needs a positive process id, got: " + pidText);
            }
            else if (source == "device")
            {
                if (pidText != null) throw new UsageException("--pid is only valid with --gegenueber app");
                if (device == null) device = "default";
            }
            else throw new UsageException("--gegenueber must be app or device, got: " + source);
            if (mic.Length == 0 || (device != null && device.Length == 0)) throw new UsageException("device id must not be empty");

            string processName = null;
            if (pid > 0)
            {
                try { processName = Process.GetProcessById(pid).ProcessName; }
                catch (Exception) { Events.Error("geraet", "no running process with pid " + pid, true, "gegenueber", 0); return ExitDevice; }
            }

            List<string> leftovers;
            int firstIndex;
            try
            {
                outDir = Path.GetFullPath(outDir);
                Directory.CreateDirectory(outDir);
                firstIndex = ScanOutDir(outDir, out leftovers);
            }
            catch (Exception e) { Events.Error("ausgabe", "output directory not usable: " + e.Message, true, null, 0); return ExitIo; }

            // open both tracks; a chosen device that is missing falls back to the Windows-Standard
            var fallbacks = new List<JObj>();
            Track eigene, gegenueber;
            try { eigene = OpenEndpointTrack("eigene", Wasapi.eCapture, mic, fallbacks); }
            catch (Exception e) { return DeviceError("eigene", e); }
            try
            {
                gegenueber = pid > 0 ? Track.App("gegenueber", pid, processName)
                                     : OpenEndpointTrack("gegenueber", Wasapi.eRender, device, fallbacks);
            }
            catch (Exception e) { return DeviceError("gegenueber", e); }

            var tracks = new[] { eigene, gegenueber };
            Exception aecError = null;
            EchoCanceller aec = aecOn ? StartAec(out aecError) : null;
            T0 = Clock.Now();
            try
            {
                CreateWriters(tracks, outDir, firstIndex, sectionSeconds, aec);
            }
            catch (Exception e) { Events.Error("ausgabe", "cannot create section file: " + e.Message, true, null, 0); return ExitIo; }

            var enumerator = Wasapi.Enumerator();
            var watcher = new DeviceWatcher(tracks);
            int hrReg = enumerator.RegisterEndpointNotificationCallback(watcher);
            if (hrReg < 0) Events.Error("geraet", "device notifications unavailable; device switches are not detected", false, null, hrReg);

            Events.Emit(new JObj {
                { "event", "gestartet" }, { "t0_qpc", T0 }, { "out_dir", outDir }, { "section_seconds", sectionSeconds },
                { "first_index", firstIndex }, { "leftover_parts", leftovers },
                { "tracks", DescribeTracks(tracks) } });
            foreach (var fb in fallbacks) Events.Emit(fb);
            if (aecError != null) ReportAecError(aecError);

            int exit = RunRecording(tracks);
            if (hrReg >= 0) enumerator.UnregisterEndpointNotificationCallback(watcher);
            return exit;
        }

        static readonly ManualResetEvent stop = new ManualResetEvent(false);
        static int abortExit;

        // Ends the recording from a track thread (e.g. output failure, exit 4).
        // The first code wins.
        public static void Abort(int exitCode)
        {
            Interlocked.CompareExchange(ref abortExit, exitCode, 0);
            stop.Set();
        }

        // Runs opened tracks (writers created, T0 set) until "stop", EOF or
        // Abort(), then finishes them and emits "beendet". Returns the exit code.
        public static int RunRecording(Track[] tracks)
        {
            foreach (var t in tracks) { var tt = t; t.Thread = new Thread(tt.Run) { IsBackground = true, Name = t.Name }; t.Thread.Start(); }

            new Thread(() => ReadCommands(stop)) { IsBackground = true }.Start();
            while (!stop.WaitOne(100))
            {
                var o = new JObj { { "event", "pegel" }, { "seconds", Clock.Now() - T0 } };
                foreach (var t in tracks)
                {
                    double[] l = t.Writer.TakeLevel();
                    o.Add(t.Name, new JObj { { "rms", Math.Round(l[0], 5) }, { "peak", Math.Round(l[1], 5) } });
                }
                Events.Emit(o);
            }

            double tStop = Clock.Now();
            foreach (var t in tracks) { t.StopAt = tStop; t.Stop = true; }
            int exit = ExitOk;
            foreach (var t in tracks)
                if (!t.Thread.Join(10000))
                {
                    Events.Error("spur", t.Name + ": track did not stop; its open .part file stays as is (use repair)", true, t.Name, 0);
                    exit = ExitInternal;
                }
            if (abortExit != 0) exit = abortExit; // set by a track thread before it ended

            Events.Emit(new JObj { { "event", "beendet" }, { "wall_seconds", tStop - T0 }, { "exit_code", exit }, { "tracks", Summary(tracks) } });
            return exit;
        }

        // "tracks" of "beendet".
        public static JObj Summary(Track[] tracks)
        {
            var summary = new JObj();
            foreach (var t in tracks)
            {
                var o = new JObj {
                    { "seconds", t.Writer.Seconds }, { "padded_seconds", t.Writer.PaddedSeconds },
                    { "sections", t.Writer.Sections }, { "device_switches", t.Switches } };
                if (t.Writer.Aec != null) o.Add("aec", t.Writer.Aec.Summary());
                summary.Add(t.Name, o);
            }
            return summary;
        }

        // --aec on: the echo cancellation of the Eigene Spur (ADR 0006). Without a
        // usable DSP the recording runs as with --aec off (error reported after "gestartet").
        public static EchoCanceller StartAec(out Exception error)
        {
            error = null;
            try { return EchoCanceller.Start(); }
            catch (Exception e) { error = e; return null; }
        }

        public static void ReportAecError(Exception e)
        {
            var ce = e as COMException;
            Events.Error("aec", "eigene: echo cancellation unavailable, recording without it: " + e.Message, false, "eigene",
                ce != null ? ce.ErrorCode : 0);
        }

        // Writers of tracks[0] (Eigene Spur) and tracks[1] (Gegenueber-Spur), T0 set.
        // With aec the Eigene Spur is resampled to 16 kHz and written behind the
        // echo cancellation, whose reference is the Gegenueber-Spur's timeline.
        public static void CreateWriters(Track[] tracks, string outDir, int firstIndex, double sectionSeconds, EchoCanceller aec)
        {
            Track eigene = tracks[0], gegenueber = tracks[1];
            eigene.Writer = new TrackWriter(eigene.Name, outDir, firstIndex, aec != null ? EchoCanceller.Rate : eigene.Rate, T0, sectionSeconds);
            gegenueber.Writer = new TrackWriter(gegenueber.Name, outDir, firstIndex, gegenueber.Rate, T0, sectionSeconds);
            if (aec == null) return;
            eigene.Writer.AttachEchoCanceller(aec);
            gegenueber.Writer.AttachReference(new ReferenceTap(aec.Reference));
            eigene.MicResampler = new Resampler(eigene.Rate);
            eigene.Aec = aec; gegenueber.Aec = aec;
        }

        // "tracks" of "gestartet"; eigene.aec tells whether the echo cancellation runs.
        public static JObj DescribeTracks(Track[] tracks)
        {
            var eigene = tracks[0].Describe();
            eigene.Add("aec", tracks[0].Writer.Aec != null);
            return new JObj { { tracks[0].Name, eigene }, { tracks[1].Name, tracks[1].Describe() } };
        }

        static Track OpenEndpointTrack(string name, int flow, string id, List<JObj> fallbacks)
        {
            if (id == "default")
            {
                IMMDevice def = Wasapi.DefaultDevice(flow);
                if (def == null) throw new Exception("no Windows default device");
                return Track.Endpoint(name, flow, def, true);
            }
            IMMDevice dev = Wasapi.DeviceById(id, flow);
            if (dev != null) return Track.Endpoint(name, flow, dev, false);
            IMMDevice fallback = Wasapi.DefaultDevice(flow);
            if (fallback == null) throw new Exception("device not found and no Windows default device: " + id);
            var t = Track.Endpoint(name, flow, fallback, true);
            fallbacks.Add(new JObj {
                { "event", "geraet_gewechselt" }, { "track", name }, { "reason", "geraet_fehlt" },
                { "old_id", id }, { "old_name", null }, { "new_id", t.DeviceId }, { "new_name", t.DeviceName },
                { "at_seconds", 0.0 }, { "gap_seconds", 0.0 }, { "sample_rate", t.Rate }, { "new_section", false } });
            return t;
        }

        static int DeviceError(string track, Exception e)
        {
            var ce = e as COMException;
            Events.Error("geraet", track + ": " + e.Message, true, track, ce != null ? ce.ErrorCode : 0);
            return ExitDevice;
        }

        static readonly Regex SectionName = new Regex(@"^(eigene|gegenueber)-(\d{5,})\.wav(\.part)?$", RegexOptions.IgnoreCase);

        // Lists leftover .part files (never touched) and returns the first free section index.
        static int ScanOutDir(string dir, out List<string> leftovers)
        {
            leftovers = new List<string>();
            int next = 0;
            foreach (string path in Directory.GetFiles(dir))
            {
                string name = Path.GetFileName(path);
                if (name.EndsWith(".part", StringComparison.OrdinalIgnoreCase)) leftovers.Add(path);
                var m = SectionName.Match(name);
                if (m.Success) next = Math.Max(next, int.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture) + 1);
            }
            leftovers.Sort(StringComparer.OrdinalIgnoreCase);
            return next;
        }

        static void ReadCommands(ManualResetEvent stop)
        {
            try
            {
                string line;
                while ((line = Console.In.ReadLine()) != null)
                {
                    line = line.Trim();
                    if (line == "stop") break;
                    if (line.Length > 0) Events.Error("befehl", "unknown command on stdin: " + line, false, null, 0);
                }
            }
            catch (Exception e) { Console.Error.WriteLine("VoxaCapture: stdin: " + e.Message); }
            stop.Set(); // "stop" or EOF
        }

        // ----------------------------------------------------------- devices
        static int Devices()
        {
            JObj result;
            try
            {
                result = new JObj {
                    { "event", "geraete" },
                    { "inputs", ListDevices(Wasapi.eCapture) },
                    { "outputs", ListDevices(Wasapi.eRender) },
                    { "apps", ListApps() } };
            }
            catch (Exception e)
            {
                Events.Error("geraet", "device list failed: " + e.Message, true, null, e is COMException ? ((COMException)e).ErrorCode : 0);
                return ExitDevice;
            }
            Events.Emit(result);
            return ExitOk;
        }

        static List<IMMDevice> ActiveDevices(int flow)
        {
            var list = new List<IMMDevice>();
            IMMDeviceCollection col;
            Wasapi.Check(Wasapi.Enumerator().EnumAudioEndpoints(flow, Wasapi.DEVICE_STATE_ACTIVE, out col), "EnumAudioEndpoints");
            int n;
            Wasapi.Check(col.GetCount(out n), "GetCount");
            for (int i = 0; i < n; i++)
            {
                IMMDevice dev;
                if (col.Item(i, out dev) >= 0 && dev != null) list.Add(dev);
            }
            return list;
        }

        static List<object> ListDevices(int flow)
        {
            IMMDevice def = Wasapi.DefaultDevice(flow);
            string defId = def != null ? Wasapi.Id(def) : null;
            var list = new List<object>();
            foreach (var dev in ActiveDevices(flow))
            {
                string id = Wasapi.Id(dev);
                object rate = null, channels = null;
                try
                {
                    // reads the shared-mode mix format; no audio is opened
                    object o;
                    Wasapi.Check(dev.Activate(ref Wasapi.IID_IAudioClient, Wasapi.CLSCTX_ALL, IntPtr.Zero, out o), "Activate");
                    var c = (IAudioClient)o;
                    IntPtr fmt;
                    Wasapi.Check(c.GetMixFormat(out fmt), "GetMixFormat");
                    channels = (int)Marshal.ReadInt16(fmt, 2);
                    rate = Marshal.ReadInt32(fmt, 4);
                    Marshal.FreeCoTaskMem(fmt);
                    Marshal.ReleaseComObject(c);
                }
                catch (Exception e) { Console.Error.WriteLine("VoxaCapture: mix format of " + id + ": " + e.Message); }
                list.Add(new JObj {
                    { "id", id }, { "name", Wasapi.FriendlyName(dev) }, { "is_default", id == defId },
                    { "sample_rate", rate }, { "channels", channels } });
            }
            return list;
        }

        // Processes with an audio session on any active playback device.
        static List<object> ListApps()
        {
            var active = new Dictionary<int, bool>();
            foreach (var dev in ActiveDevices(Wasapi.eRender))
            {
                try
                {
                    object o;
                    Wasapi.Check(dev.Activate(ref Wasapi.IID_IAudioSessionManager2, Wasapi.CLSCTX_ALL, IntPtr.Zero, out o), "Activate(sessions)");
                    IAudioSessionEnumerator sessions;
                    Wasapi.Check(((IAudioSessionManager2)o).GetSessionEnumerator(out sessions), "GetSessionEnumerator");
                    int n;
                    Wasapi.Check(sessions.GetCount(out n), "GetCount");
                    for (int i = 0; i < n; i++)
                    {
                        object s;
                        if (sessions.GetSession(i, out s) < 0 || s == null) continue;
                        var ctl = (IAudioSessionControl2)s;
                        uint pid; int state;
                        if (ctl.GetProcessId(out pid) < 0 || pid == 0 || ctl.GetState(out state) < 0) continue;
                        bool on = state == 1; // AudioSessionStateActive
                        bool known;
                        active[(int)pid] = (active.TryGetValue((int)pid, out known) && known) || on;
                    }
                }
                catch (Exception e) { Console.Error.WriteLine("VoxaCapture: sessions: " + e.Message); }
            }
            var list = new List<object>();
            foreach (var kv in active)
            {
                string name;
                try { name = Process.GetProcessById(kv.Key).ProcessName; }
                catch (Exception) { continue; } // process already gone
                list.Add(new JObj { { "pid", kv.Key }, { "name", name }, { "active", kv.Value } });
            }
            return list;
        }

        // ------------------------------------------------------------ repair
        static int Repair(string[] args)
        {
            if (args.Length < 2) throw new UsageException("repair needs at least one FILE");
            int exit = ExitOk;
            for (int i = 1; i < args.Length; i++) exit = Math.Max(exit, RepairOne(args[i]));
            return exit;
        }

        // Rewrites the RIFF and data sizes from the real file size (spike design
        // rule 4, like spikes/audio-capture/common/trackwriter.py:repair_wav, commit 2189dbc).
        // Only the two size fields are written; idempotent.
        static int RepairOne(string path)
        {
            FileStream fs;
            try { fs = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.Read); }
            catch (Exception e) { Events.Error("ausgabe", path + ": " + e.Message, true, null, 0); return ExitIo; }
            using (fs)
            {
                var r = new BinaryReader(fs, Encoding.ASCII, true);
                long size = fs.Length;
                if (size < 12 || Tag(r) != "RIFF") return BadWav(path, "no RIFF header");
                uint oldRiff = r.ReadUInt32();
                if (Tag(r) != "WAVE") return BadWav(path, "not a WAVE file");
                long pos = 12, dataStart = -1, sizeField = -1;
                uint oldData = 0, byteRate = 0;
                int blockAlign = 0;
                while (pos + 8 <= size)
                {
                    fs.Position = pos;
                    string id = Tag(r);
                    uint len = r.ReadUInt32();
                    if (id == "fmt " && len >= 16 && pos + 8 + 16 <= size)
                    {
                        r.ReadUInt16(); r.ReadUInt16(); r.ReadUInt32();
                        byteRate = r.ReadUInt32(); blockAlign = r.ReadUInt16();
                    }
                    if (id == "data") { dataStart = pos + 8; sizeField = pos + 4; oldData = len; break; }
                    pos += 8 + (long)len + (len & 1);
                }
                if (dataStart < 0 || blockAlign <= 0 || byteRate == 0) return BadWav(path, "no fmt/data chunk");
                long newData = (size - dataStart) / blockAlign * blockAlign;
                long maxData = (uint.MaxValue - (dataStart - 8)) / blockAlign * blockAlign;
                if (newData > maxData) newData = maxData;
                var w = new BinaryWriter(fs, Encoding.ASCII, true);
                fs.Position = 4; w.Write((uint)(dataStart - 8 + newData));
                fs.Position = sizeField; w.Write((uint)newData);
                w.Flush();
                fs.Flush(true);
                Events.Emit(new JObj {
                    { "event", "repariert" }, { "file", Path.GetFullPath(path) }, { "old_data_bytes", oldData },
                    { "data_bytes", newData }, { "seconds", newData / (double)byteRate }, { "changed", oldData != newData || oldRiff != (uint)(dataStart - 8 + newData) } });
            }
            return ExitOk;
        }

        static string Tag(BinaryReader r) { return Encoding.ASCII.GetString(r.ReadBytes(4)); }

        static int BadWav(string path, string why)
        {
            Events.Error("wav", path + ": " + why, true, null, 0);
            return ExitBadWav;
        }
    }
}
