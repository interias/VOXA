// Measurement bench of the AEC spike (docs/spikes/0002-echounterdrueckung.md).
// Builds synthetic scenes (reference = Gegenueber-Spur, mic = Eigene Spur with
// a delayed room echo of the reference, own voice and sensor noise), runs every
// candidate over them and prints the result tables (Markdown) plus JSON lines.
//
//   AecBench.exe [OUTDIR] [--quick] [--only NAME-PREFIX] [--diag] [--probe]
//
// --quick shortens the drift runs to 3 min (instead of 10 and 5 min).
// --diag runs the drift diagnosis instead (DSP buffer timestamps with the true
// clock ratio; 3 min conversations with and without drift and jump).
// --probe only lists the property keys of the DSP with their default values.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;

namespace AecSpike
{
    interface IAec
    {
        string Name { get; }
        // Echo-cancels a whole 16 kHz mono recording; result has mic.Length samples.
        short[] Process(short[] mic, short[] reference);
    }

    class Scene
    {
        public string Name;
        public float[] Far, Near, Echo;
        public short[] Mic, Reference;
        public bool[] ReferenceAbsent; // loopback delivers no packets here
        public double NearDb, EchoDb;  // nominal levels (RMS over the active part), dBFS
        public double Seconds { get { return Mic.Length / (double)Signals.Rate; } }
    }

    static class Bench
    {
        const int R = Signals.Rate;
        const double FarDb = -20, EchoDb = -26, NearDb = -26, NoiseDb = -70;
        static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
        static StreamWriter json, md;
        static bool quick, diag;

        [MTAThread]
        static int Main(string[] args)
        {
            string outDir = "out", only = null;
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--quick") quick = true;
                else if (args[i] == "--diag") diag = true;
                else if (args[i] == "--only") only = args[++i];
                else if (args[i] == "--probe")
                {
                    object dmo = WindowsDsp.Create();
                    foreach (string p in WindowsDsp.DescribeProperties((IPropertyStore)dmo)) Console.WriteLine(p);
                    System.Runtime.InteropServices.Marshal.ReleaseComObject(dmo);
                    return 0;
                }
                else outDir = args[i];
            }
            Directory.CreateDirectory(outDir);
            json = new StreamWriter(Path.Combine(outDir, "results.jsonl"), false, new UTF8Encoding(false));
            md = new StreamWriter(Path.Combine(outDir, "results.md"), false, new UTF8Encoding(false));
            Console.OutputEncoding = new UTF8Encoding(false);
            Line("# AEC-Spike, " + DateTime.Now.ToString("yyyy-MM-dd HH:mm", Inv) + (quick ? " (quick)" : ""));

            var candidates = new List<IAec> {
                new WindowsDsp(512, 0, false),
                new WindowsDsp(512, 2, true),
                new TrackedAec(new WindowsDsp(256, 0, false)),
                new TrackedAec(new WindowsDsp(256, 1, false)),
                new TrackedAec(new WindowsDsp(256, 1, false), true),
                new TrackedAec(new WindowsDsp(256, 2, false)),
                new TrackedAec(new WindowsDsp(256, 1, true)),
                new TrackedAec(new WindowsDsp(256, 2, true)),
                new SpeexMdf(256, 512, false),
                new SpeexMdf(256, 512, true),
                new TrackedAec(new SpeexMdf(256, 256, false)),
                new TrackedAec(new SpeexMdf(256, 256, true)),
            };
            if (only != null) candidates.RemoveAll(c => !c.Name.StartsWith(only, StringComparison.OrdinalIgnoreCase));
            // without tracking every candidate fails on drift: the scenarios added for
            // double talk, reverberation and device switches only run the tracked ones
            var tracked = candidates.FindAll(c => c is TrackedAec);

            if (diag)
            {
                Section("Diagnose DSP-Zeitstempel mit Taktverhältnis, Drift 1 ms/min");
                {
                    var s = Conversation(180, 100, 1.0, -1, 0, false);
                    double eps = 1.0 / 60000;
                    foreach (double ratio in new[] { 1.0, 1 + eps, 1 - eps })
                    {
                        var dsp = new WindowsDsp(512, 0, false) { MicClockRatio = ratio };
                        double cpu;
                        var y = Run(dsp, s, out cpu);
                        Row(dsp, s, "diag", new[] { "MicClockRatio", ratio.ToString("F6", Inv), "ERLE 10-85 s", F(Erle(s, y, 0, 10, 85), 1),
                            "ERLE 95-180 s", F(Erle(s, y, 0, 95, 180), 1) });
                    }
                }
                Section("Diagnose Wechselrede 3 min");
                foreach (var v in new[] { new[] { 0.0, -1 }, new[] { 1.0, -1 }, new[] { 0.0, 85 }, new[] { 10.0, -1 }, new[] { 0.1, -1 } })
                {
                    var s = Conversation(180, 100, v[0], v[1], 43, false);
                    foreach (var c in candidates)
                    {
                        double cpu;
                        var y = Run(c, s, out cpu);
                        Row(c, s, "diag", Tracker(c, new[] { "Drift ms/min", F(v[0], 1), "Sprung bei", F(v[1], 0), "ERLE 10-85 s", F(Erle(s, y, 0, 10, 85), 1),
                            "ERLE 95-180 s", F(Erle(s, y, 0, 95, 180), 1) }));
                    }
                }
                json.Dispose(); md.Dispose();
                return 0;
            }

            var latency = new Dictionary<string, int>();
            Section("Durchlass: nur eigene Stimme, Referenz Nullen (20 s)");
            var own = OwnOnly(20);
            foreach (var c in candidates)
            {
                double cpu;
                var y = Run(c, own, out cpu);
                int lag = BestLag(y, own.Near, 0, (int)(20 * R), 1600);
                latency[c.Name] = lag;
                Row(c, own, "durchlass", new[] { "Latenz ms", F(lag * 1000.0 / R, 1), "Korrelation", F(Corr(y, own.Near, lag, 0, own.Mic.Length), 3),
                    "Pegel dB", F(LevelDb(y, own.Near, lag, 0, own.Mic.Length), 1) });
            }

            Section("Dämpfung: nur Gegenüber, Versatz 20/100/200 ms (40 s, Auswertung 20-40 s)");
            foreach (int ms in new[] { 20, 100, 200 })
            {
                var s = FarOnly(40, ms);
                foreach (var c in candidates)
                {
                    double cpu;
                    var y = Run(c, s, out cpu);
                    int lag = latency[c.Name];
                    Row(c, s, "daempfung", new[] { "Versatz ms", ms.ToString(Inv), "ERLE dB", F(Erle(s, y, lag, 20, 40), 1),
                        "t10 s", T(Reach(s, y, lag, 0, 40, 10)), "t20 s", T(Reach(s, y, lag, 0, 40, 20)),
                        "CPU ms/s", F(cpu, 2) });
                }
            }

            Section("Dämpfung bei Nachhall T60 0,4 s (Raum 0,6 s, länger als die Echolänge 256 ms), nur Gegenüber (40 s, Auswertung 20-40 s)");
            foreach (int ms in new[] { 20, 200 })
            {
                var s = FarOnly(40, ms, Signals.Room(7, 0.4, 0.6));
                foreach (var c in tracked)
                {
                    double cpu;
                    var y = Run(c, s, out cpu);
                    int lag = latency[c.Name];
                    Row(c, s, "daempfung_t60", new[] { "Versatz ms", ms.ToString(Inv), "ERLE dB", F(Erle(s, y, lag, 20, 40), 1),
                        "t10 s", T(Reach(s, y, lag, 0, 40, 10)), "t20 s", T(Reach(s, y, lag, 0, 40, 20)) });
                }
            }

            // Own voice level / f0 / room: the round-1 case (equal levels, f0 200 Hz against
            // 120 Hz) and harder ones: own voice 6 and 10 dB under the echo, f0 close to the
            // far end, longer reverberation. 60 s of double talk give ~400 windows.
            Section("Doppelsprechen: Gegenüber allein 0-15 s, beide 15-75 s, Versatz 100 ms");
            var dtVariants = new[] {
                new { Label = "gleich laut, f0 200 Hz", NearDb = NearDb, F0 = 200.0, T60 = 0.2 },
                new { Label = "-6 dB, f0 200 Hz", NearDb = NearDb - 6, F0 = 200.0, T60 = 0.2 },
                new { Label = "-6 dB, f0 130 Hz", NearDb = NearDb - 6, F0 = 130.0, T60 = 0.2 },
                new { Label = "-6 dB, f0 130 Hz, T60 0,4 s", NearDb = NearDb - 6, F0 = 130.0, T60 = 0.4 },
                new { Label = "-10 dB, f0 130 Hz", NearDb = NearDb - 10, F0 = 130.0, T60 = 0.2 },
            };
            foreach (var v in dtVariants)
            {
                var s = DoubleTalk(75, 100, v.NearDb, v.F0, Signals.Room(7, v.T60, v.T60 > 0.2 ? 0.6 : 0.25));
                int a = 15 * R, b = s.Mic.Length;
                var raw = OwnVoiceLoss(s, s.Mic, 0, 15, s.Seconds);
                Line("Rohes Mikrofon (" + v.Label + "): Korrelation " + F(Corr(s.Mic, s.Near, 0, a, b), 3) + ", " + raw[1] + " Fenster");
                foreach (var c in tracked)
                {
                    double cpu;
                    var y = Run(c, s, out cpu);
                    int lag = latency[c.Name];
                    Row(c, s, "doppelsprechen", Join(new[] { "Variante", v.Label,
                        "Korrelation eigene Stimme", F(Corr(y, s.Near, lag, a, b), 3),
                        "Pegel eigene Stimme dB", F(LevelDb(y, s.Near, lag, a, b), 1) },
                        OwnVoiceLoss(s, y, lag, 15, s.Seconds),
                        new[] { "ERLE Gegenüber allein dB", F(Erle(s, y, lag, 10, s.Seconds), 1),
                        "Kennzahl dB", F(Kennzahl(s, y, lag, 10, s.Seconds), 1) }));
                }
            }

            double minutes = quick ? 3 : 10;
            Section("Drift 1 ms/min und Sprung +43 ms bei 85 s, Wechselrede " + minutes + " min, Versatz 100 ms");
            {
                var s = Conversation(minutes * 60, 100, 1.0, 85, 43, false);
                double end = s.Seconds;
                foreach (var c in candidates)
                {
                    double cpu;
                    var y = Run(c, s, out cpu);
                    int lag = latency[c.Name];
                    Row(c, s, "drift", Tracker(c, Join(new[] { "ERLE 10-85 s", F(Erle(s, y, lag, 10, 85), 1),
                        "ERLE 85-95 s", F(Erle(s, y, lag, 85, 95), 1),
                        "Erholung t20 s", T(Reach(s, y, lag, 85, end, 20) - 85),
                        "ERLE letzte min", F(Erle(s, y, lag, end - 60, end), 1),
                        "Korrelation eigene Stimme", F(Corr(y, s.Near, lag, 10 * R, s.Mic.Length), 3),
                        "roh", F(Corr(s.Mic, s.Near, 0, 10 * R, s.Mic.Length), 3),
                        "ERLE gesamt", F(Erle(s, y, lag, 10, end), 1),
                        "Kennzahl dB", F(Kennzahl(s, y, lag, 10, end), 1),
                        "CPU ms/s", F(cpu, 2) }, OwnVoiceLoss(s, y, lag, 10, end))));
                }
            }

            double hardMinutes = quick ? 3 : 5;
            Section("Schwere Wechselrede mit Drift 1 ms/min: eigene Stimme -6 dB, f0 130 Hz, 50 % der Wechsel mit 1-2 s Überlappung, " + hardMinutes + " min, Versatz 100 ms");
            {
                var s = Conversation(hardMinutes * 60, 100, 1.0, -1, 0, false, NearDb - 6, 130, 0.5, 1, 2);
                double end = s.Seconds;
                foreach (var c in tracked)
                {
                    double cpu;
                    var y = Run(c, s, out cpu);
                    int lag = latency[c.Name];
                    Row(c, s, "drift_schwer", Tracker(c, Join(new[] { "ERLE 30 s-Ende", F(Erle(s, y, lag, 30, end), 1),
                        "ERLE letzte min", F(Erle(s, y, lag, end - 60, end), 1),
                        "Korrelation eigene Stimme", F(Corr(y, s.Near, lag, 30 * R, s.Mic.Length), 3),
                        "roh", F(Corr(s.Mic, s.Near, 0, 30 * R, s.Mic.Length), 3),
                        "Kennzahl dB", F(Kennzahl(s, y, lag, 30, end), 1) }, OwnVoiceLoss(s, y, lag, 30, end))));
                }
            }

            // At 60 s the microphone changes: new room, echo 50 ms later and 3 dB louder.
            // "weiter": tracker and AEC keep running; "neu": both start afresh at the switch.
            Section("Gerätewechsel bei 60 s (neuer Raum, Versatz 100 -> 150 ms, Echo +3 dB), Wechselrede 2 min ohne Drift");
            {
                var s = DeviceSwitch(120, 60);
                int sw = 60 * R;
                foreach (var c in tracked)
                    foreach (bool restart in new[] { false, true })
                    {
                        double cpu;
                        short[] y;
                        if (!restart) y = Run(c, s, out cpu);
                        else
                        {
                            var y1 = c.Process(Slice(s.Mic, 0, sw), Slice(s.Reference, 0, sw));
                            var y2 = c.Process(Slice(s.Mic, sw, s.Mic.Length), Slice(s.Reference, sw, s.Mic.Length));
                            y = new short[s.Mic.Length];
                            Array.Copy(y1, 0, y, 0, sw); Array.Copy(y2, 0, y, sw, y2.Length);
                        }
                        int lag = latency[c.Name];
                        Row(c, s, "geraetewechsel", Tracker(c, Join(new[] { "Nach dem Wechsel", restart ? "neu" : "weiter",
                            "ERLE 50-60 s", F(Erle(s, y, lag, 50, 60), 1),
                            "ERLE 60-70 s", F(Erle(s, y, lag, 60, 70), 1),
                            "t20 nach Wechsel s", T(Reach(s, y, lag, 60, s.Seconds, 20) - 60),
                            "ERLE 70-120 s", F(Erle(s, y, lag, 70, 120), 1) }, OwnVoiceLoss(s, y, lag, 60, s.Seconds))));
                    }
            }

            Section("Referenz-Stille: Gegenüber mit 10-s-Pausen, eigene Stimme in den Pausen (Nullen gegen keine Pakete)");
            {
                var s = Conversation(120, 100, 0, -1, 0, true);
                foreach (var c in candidates)
                    foreach (bool absent in new[] { false, true })
                    {
                        var dsp = c as WindowsDsp;
                        if (absent && dsp == null) continue; // the MDF port needs a reference frame per frame: zeros
                        if (dsp != null) dsp.ReferenceAbsent = absent ? s.ReferenceAbsent : null;
                        double cpu;
                        var y = Run(c, s, out cpu);
                        if (dsp != null) dsp.ReferenceAbsent = null;
                        int lag = latency[c.Name];
                        Row(c, s, "referenz_stille", new[] { "Referenz", absent ? "keine Pakete" : "Nullen",
                            "abgewiesen", dsp != null && dsp.InputRefused != 0 ? "0x" + dsp.InputRefused.ToString("X8") + " bei " + F(Tail0(y), 1) + " s" : "nein",
                            "Korrelation eigene Stimme", F(Corr(y, s.Near, lag, 10 * R, s.Mic.Length), 3),
                            "ERLE Gegenüber allein dB", F(Erle(s, y, lag, 10, s.Seconds), 1) });
                    }
            }
            json.Dispose(); md.Dispose();
            return 0;
        }

        // ---------------------------------------------------------- scenes
        static float[] Echo(float[] far, Func<int, double> delayMs, float[] room, double echoDb)
        {
            var echo = Signals.Convolve(Signals.Delay(far, i => delayMs(i) * R / 1000.0), room ?? Signals.Room(7, 0.2, 0.25));
            Signals.Normalize(echo, echoDb);
            return echo;
        }

        static Scene Make(string name, float[] far, float[] near, Func<int, double> delayMs, bool[] absent, double nearDb = NearDb, float[] room = null)
        {
            return Compose(name, far, near, Echo(far, delayMs, room, EchoDb), absent, nearDb);
        }

        static Scene Compose(string name, float[] far, float[] near, float[] echo, bool[] absent, double nearDb)
        {
            int n = far.Length;
            var noise = Signals.Noise(11, n, NoiseDb);
            var mic = new float[n];
            for (int i = 0; i < n; i++) mic[i] = echo[i] + near[i] + noise[i];
            return new Scene { Name = name, Far = far, Near = near, Echo = echo, Mic = Signals.ToPcm(mic), Reference = Signals.ToPcm(far), ReferenceAbsent = absent,
                NearDb = nearDb, EchoDb = EchoDb };
        }

        static Scene OwnOnly(double seconds)
        {
            int n = (int)(seconds * R);
            var far = new float[n];
            var near = Signals.Voice(2, 200, seconds, NearDb, 0.2, 0.8);
            return Make("nur eigene Stimme", far, near, i => 100, null);
        }

        static Scene FarOnly(double seconds, int delayMs, float[] room = null)
        {
            var far = Signals.Voice(1, 120, seconds, FarDb, 0.2, 0.8);
            return Make("nur Gegenüber, " + delayMs + " ms", far, new float[far.Length], i => delayMs, null, NearDb, room);
        }

        static Scene DoubleTalk(double seconds, int delayMs, double nearDb, double f0, float[] room)
        {
            var far = Signals.Voice(1, 120, seconds, FarDb, 0.2, 0.8);
            var near = Signals.Voice(2, f0, seconds, nearDb, 0.2, 0.8);
            for (int i = 0; i < 15 * R; i++) near[i] = 0;
            return Make("Doppelsprechen", far, near, i => delayMs, null, nearDb, room);
        }

        // Conversation without drift; at switchAt seconds the echo path changes
        // (other room, 150 instead of 100 ms, 3 dB louder): a new microphone.
        static Scene DeviceSwitch(double seconds, double switchAt)
        {
            var s = Conversation(seconds, 100, 0, -1, 0, false);
            var after = Echo(s.Far, i => 150, Signals.Room(8, 0.2, 0.25), EchoDb + 3);
            var echo = (float[])s.Echo.Clone();
            for (int i = (int)(switchAt * R); i < echo.Length; i++) echo[i] = after[i];
            return Compose("Gerätewechsel", s.Far, s.Near, echo, null, NearDb);
        }

        // Alternating turns of 4-10 s (a share of overlapShare starts overlapMin to
        // overlapMax s early). Delay grows by driftMsPerMin and steps by jumpMs at
        // jumpAt seconds. With gaps, the far end pauses 10 s between its turns and
        // the loopback delivers no packets there.
        static Scene Conversation(double seconds, int delayMs, double driftMsPerMin, double jumpAt, double jumpMs, bool gaps,
            double nearDb = NearDb, double nearF0 = 200, double overlapShare = 0.3, double overlapMin = 0.5, double overlapMax = 1)
        {
            int n = (int)(seconds * R);
            var far = Signals.Voice(1, 120, seconds, FarDb, 0.2, 0.8);
            var near = Signals.Voice(2, nearF0, seconds, nearDb, 0.2, 0.8);
            var farGate = new double[n]; var nearGate = new double[n];
            var rnd = new Random(5);
            int pos = 0; bool farTurn = true;
            while (pos < n)
            {
                int len = (int)((gaps && !farTurn ? 10 : 4 + 6 * rnd.NextDouble()) * R);
                int overlap = !gaps && rnd.NextDouble() < overlapShare ? (int)((overlapMin + (overlapMax - overlapMin) * rnd.NextDouble()) * R) : 0;
                var gate = farTurn ? farGate : nearGate;
                for (int i = Math.Max(0, pos - overlap); i < Math.Min(n, pos + len); i++) gate[i] = 1;
                pos += len; farTurn = !farTurn;
            }
            Smooth(farGate); Smooth(nearGate);
            var absent = gaps ? new bool[n] : null;
            for (int i = 0; i < n; i++)
            {
                far[i] = (float)(far[i] * farGate[i]); near[i] = (float)(near[i] * nearGate[i]);
                if (gaps) absent[i] = farGate[i] == 0;
            }
            double drift = driftMsPerMin / 60.0;
            return Make(gaps ? "Referenz-Stille" : "Wechselrede mit Drift", far, near,
                i => delayMs + drift * i / R + (jumpAt >= 0 && i >= jumpAt * R ? jumpMs : 0), absent, nearDb);
        }

        // 20 ms raised-cosine ramps at gate edges, zero stays exactly zero.
        static void Smooth(double[] g)
        {
            int w = R / 50;
            var src = (double[])g.Clone();
            for (int i = 0; i < g.Length; i++)
            {
                if (src[i] == 0) continue;
                int d = w;
                for (int k = 1; k <= w; k++)
                    if ((i - k >= 0 && src[i - k] == 0) || (i + k < g.Length && src[i + k] == 0)) { d = k; break; }
                g[i] = 0.5 - 0.5 * Math.Cos(Math.PI * d / w);
            }
        }

        // --------------------------------------------------------- running
        static short[] Run(IAec c, Scene s, out double cpuMsPerSecond)
        {
            var p = Process.GetCurrentProcess();
            GC.Collect();
            p.Refresh();
            TimeSpan before = p.TotalProcessorTime;
            var y = c.Process(s.Mic, s.Reference);
            p.Refresh();
            cpuMsPerSecond = (p.TotalProcessorTime - before).TotalMilliseconds / s.Seconds;
            return y;
        }

        // --------------------------------------------------------- metrics
        // Echo return loss enhancement over the windows (0.5 s) in [from, to) in
        // which only the far end is audible: 10 log10(sum mic^2 / sum out^2).
        static double Erle(Scene s, short[] y, int lag, double from, double to)
        {
            double mic = 0, outE = 0;
            foreach (int w in FarOnlyWindows(s, from, to))
            {
                mic += Energy(s.Mic, w, w + R / 2, 0);
                outE += Energy(y, w, w + R / 2, lag);
            }
            return mic > 0 ? 10 * Math.Log10(mic / Math.Max(outE, 1e-9)) : double.NaN;
        }

        // First time (s) in [from, to) at which a far-end-only window reaches db.
        static double Reach(Scene s, short[] y, int lag, double from, double to, double db)
        {
            foreach (int w in FarOnlyWindows(s, from, to))
            {
                double m = Energy(s.Mic, w, w + R / 2, 0), o = Energy(y, w, w + R / 2, lag);
                if (10 * Math.Log10(m / Math.Max(o, 1e-9)) >= db) return w / (double)R;
            }
            return double.NaN;
        }

        static IEnumerable<int> FarOnlyWindows(Scene s, double from, double to)
        {
            int w = R / 2;
            double active = Energy(s.Echo, 0, s.Echo.Length, 0) / s.Echo.Length * w;
            for (int a = (int)(from * R); a + w <= (int)(to * R) && a + w <= s.Mic.Length; a += w)
            {
                if (Energy(s.Near, a, a + w, 0) > 0) continue;
                if (Energy(s.Echo, a, a + w, 0) < 0.1 * active) continue;
                yield return a;
            }
        }

        static double Energy(short[] x, int a, int b, int lag)
        {
            double e = 0;
            for (int i = a; i < b; i++) { int j = i + lag; if (j < x.Length) e += (double)x[j] * x[j]; }
            return e;
        }

        static double Energy(float[] x, int a, int b, int lag)
        {
            double e = 0;
            for (int i = a; i < b; i++) { int j = i + lag; if (j < x.Length) e += (double)x[j] * x[j]; }
            return e;
        }

        // Pearson correlation of y[i + lag] with x[i] over [a, b).
        static double Corr(short[] y, float[] x, int lag, int a, int b)
        {
            double sx = 0, sy = 0, sxx = 0, syy = 0, sxy = 0; long n = 0;
            for (int i = a; i < b && i + lag < y.Length; i++)
            {
                double u = x[i], v = y[i + lag];
                sx += u; sy += v; sxx += u * u; syy += v * v; sxy += u * v; n++;
            }
            double cov = sxy - sx * sy / n, vx = sxx - sx * sx / n, vy = syy - sy * sy / n;
            return cov / Math.Sqrt(Math.Max(vx * vy, 1e-30));
        }

        // Level of the own voice in y relative to the original (projection), dB.
        static double LevelDb(short[] y, float[] x, int lag, int a, int b)
        {
            double sxy = 0, sxx = 0;
            for (int i = a; i < b && i + lag < y.Length; i++) { sxy += x[i] * (double)y[i + lag]; sxx += (double)x[i] * x[i]; }
            return 20 * Math.Log10(Math.Max(sxy / sxx, 1e-9));
        }

        // Window-wise loss of the own voice in double talk (the global correlation is
        // dominated by loud passages and hardly sees chopped quiet syllables): per
        // 100 ms window in [from, to) in which the own voice and the echo are both at
        // most 14 dB under their nominal level, the projection gain of y onto the
        // clean own voice in dB. Reports the share of windows losing more than 6 and
        // 10 dB, the 5th percentile, and the echo left in those windows
        // (10 log10(sum echo^2 / sum (y - gain * own)^2), noise included).
        static string[] OwnVoiceLoss(Scene s, short[] y, int lag, double from, double to)
        {
            int w = R / 10;
            double nearThr = Math.Pow(32768 * Math.Pow(10, (s.NearDb - 14) / 20), 2);
            double echoThr = Math.Pow(32768 * Math.Pow(10, (s.EchoDb - 14) / 20), 2);
            var gains = new List<double>();
            double echoSum = 0, resSum = 0;
            for (int a = (int)(from * R); a + w <= (int)(to * R) && a + w + lag <= y.Length; a += w)
            {
                double sxx = 0, sxy = 0, syy = 0, see = 0;
                for (int i = a; i < a + w; i++)
                {
                    double x = s.Near[i], v = y[i + lag];
                    sxx += x * x; sxy += x * v; syy += v * v; see += (double)s.Echo[i] * s.Echo[i];
                }
                if (sxx / w < nearThr || see / w < echoThr) continue;
                gains.Add(20 * Math.Log10(Math.Max(sxy / sxx, 1e-6)));
                echoSum += see; resSum += Math.Max(syy - sxy * sxy / sxx, 0);
            }
            if (gains.Count == 0) return new[] { "DT-Fenster", "0" };
            gains.Sort();
            return new[] { "DT-Fenster", gains.Count.ToString(Inv),
                "Verlust >6 dB %", F(100.0 * gains.FindAll(g => g < -6).Count / gains.Count, 1),
                "Verlust >10 dB %", F(100.0 * gains.FindAll(g => g < -10).Count / gains.Count, 1),
                "P5 Pegel dB", F(gains[(int)Math.Min(gains.Count - 1, 0.05 * gains.Count)], 1),
                "ERLE im Doppelsprechen dB", F(10 * Math.Log10(echoSum / Math.Max(resSum, 1e-9)), 1) };
        }

        static string[] Join(params string[][] parts)
        {
            var list = new List<string>();
            foreach (var p in parts) list.AddRange(p);
            return list.ToArray();
        }

        static short[] Slice(short[] x, int a, int b)
        {
            var r = new short[b - a];
            Array.Copy(x, a, r, 0, b - a);
            return r;
        }

        static int BestLag(short[] y, float[] x, int a, int b, int maxLag)
        {
            int best = 0; double bestC = double.MinValue;
            for (int lag = 0; lag <= maxLag; lag++)
            {
                double c = 0;
                for (int i = a; i < b && i + lag < y.Length; i += 2) c += x[i] * (double)y[i + lag];
                if (c > bestC) { bestC = c; best = lag; }
            }
            return best;
        }

        // Helper-side figure for client.log: median of the 0.5 s window ERLE over
        // the windows in which the reference is active (> -45 dBFS RMS). Uses only
        // what the helper has (mic, output, reference); double talk pulls it down.
        static double Kennzahl(Scene s, short[] y, int lag, double from, double to)
        {
            int w = R / 2;
            var list = new List<double>();
            for (int a = (int)(from * R); a + w <= (int)(to * R) && a + w <= s.Mic.Length; a += w)
            {
                if (Energy(s.Reference, a, a + w, 0) / w < 184.0 * 184.0) continue;
                list.Add(10 * Math.Log10(Math.Max(Energy(s.Mic, a, a + w, 0), 1) / Math.Max(Energy(y, a, a + w, lag), 1)));
            }
            if (list.Count == 0) return double.NaN;
            list.Sort();
            return list[list.Count / 2];
        }

        // Seconds of output before the first trailing run of zeros (where processing stopped).
        static double Tail0(short[] y)
        {
            int i = y.Length;
            while (i > 0 && y[i - 1] == 0) i--;
            return i / (double)R;
        }

        // ---------------------------------------------------------- output
        static void Line(string text) { Console.WriteLine(text); md.WriteLine(text); md.Flush(); }

        static string[] Tracker(IAec c, string[] kv)
        {
            var t = c as TrackedAec;
            if (t == null) return kv;
            var list = new List<string>(kv);
            list.AddRange(new[] { "Schätzungen", t.Estimates.ToString(Inv), "Sprünge", t.Jumps.ToString(Inv), "Drift geschätzt ms/min", F(t.DriftMsPerMin, 2) });
            return list.ToArray();
        }

        static void Section(string title) { Line(""); Line("## " + title); Line(""); }

        static void Row(IAec c, Scene s, string kind, string[] kv)
        {
            var sb = new StringBuilder("| " + c.Name);
            var js = new StringBuilder("{\"scenario\": \"" + kind + "\", \"candidate\": \"" + c.Name + "\"");
            for (int i = 0; i < kv.Length; i += 2)
            {
                sb.Append(" | " + kv[i] + ": " + kv[i + 1]);
                js.Append(", \"" + kv[i] + "\": \"" + kv[i + 1] + "\"");
            }
            Line(sb.Append(" |").ToString());
            json.WriteLine(js.Append("}").ToString());
            json.Flush();
        }

        static string F(double v, int digits) { return double.IsNaN(v) ? "–" : v.ToString("F" + digits, Inv); }
        static string T(double v) { return double.IsNaN(v) ? "nie" : v.ToString("F1", Inv); }
    }
}
