// Test driver, built only by test_capture_helper.py (csc /main:...) together
// with the helper sources. Sends both tracks of a synthetic scene through the
// helper's real path without any device: Track.Deliver (16 kHz resampler of
// the Eigene Spur) -> TrackWriter (timeline, pause cut) -> EchoCanceller
// (delay tracking, Windows Voice Capture DSP) -> section files, and the
// Gegenueber-Spur's timeline as the reference. Packets of 10 ms on an exact
// timeline (t0 = 0); in pauses of the Gegenueber-Spur it delivers no packets
// and pads like the watchdog. Prints the helper's events plus "gestartet",
// "beendet" and a "messung" line with metrics computed from the written files.
//
//   EchoTracksDriver.exe OUTDIR SCENARIO [DELAY_MS RATE]
//
// Scenes as in spike 0002 (docs/spikes/0002-echounterdrueckung, Signals.cs,
// Bench.cs), synthetic only: speech-like voices, a room (direct path plus a
// decaying noise tail), far end -20 dBFS, echo -26 dBFS, sensor noise -70 dBFS.
// The scenes are shorter than in the spike (seconds instead of minutes) to keep
// the test fast; each keeps what its assertion needs (see test_capture_helper.py).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

namespace VoxaCapture.Tests
{
    // The real DSP that refuses input after a number of frames (failure during the recording).
    class FailingDsp : VoiceCaptureDsp
    {
        int left;
        public FailingDsp(int frames) { left = frames; }
        public override int Process(short[] mic, short[] reference)
        {
            if (left-- <= 0) throw new COMException("ProcessInput(mic) failed", unchecked((int)0x80040204)); // DMO_E_NOTACCEPTING
            return base.Process(mic, reference);
        }
    }

    static class EchoTracksDriver
    {
        const double FarDb = -20, EchoDb = -26, NearDb = -26, NoiseDb = -70;
        const int R16 = 16000;
        static readonly CultureInfo Inv = CultureInfo.InvariantCulture;

        // scene
        static int micRate, farRate, micRateB;
        static double seconds, switchAt = double.NaN, farSwitchAt = double.NaN;
        static int farRateB;
        static float[] far, near, echo, mic, micB, echoB, farB;
        static bool[] farAbsent;  // per far sample: no loopback packets
        static double nearDb = NearDb;
        static bool bigPackets;

        static int Main(string[] args)
        {
            string dir = args[0], scenario = args[1];
            int delayMs = args.Length > 2 ? int.Parse(args[2], Inv) : 100;
            int rate = args.Length > 3 ? int.Parse(args[3], Inv) : 48000;
            bool aecOn = true;
            var m = new JObj { { "event", "messung" }, { "scenario", scenario } };
            switch (scenario)
            {
                case "daempfung": Scene(rate, rate, 25, delayMs, 0, -1, false, false); break;
                case "doppelsprechen": nearDb = NearDb - 6; Scene(rate, rate, 45, 100, 0, -1, true, false); break;
                case "drift": Scene(rate, rate, 60, 100, delayMs, 30, false, false); break;
                case "geraetewechsel":
                    Scene(48000, 48000, 40, 100, 0, -1, false, false);
                    Switch(15, 44100);
                    // at 25 s the Gegenueber-Spur moves to a 44.1 kHz device (same sound)
                    farSwitchAt = 25; farRateB = 44100;
                    farB = Delay(far, 48000, 44100, x => 0);
                    break;
                case "referenzpausen": Scene(rate, rate, 40, 100, 0, -1, false, true); break;
                case "ausfall_start":
                    EchoCanceller.CreateDsp = () => { throw new COMException("Class not registered", unchecked((int)0x80040154)); };
                    Scene(48000, 48000, 6, 100, 0, -1, false, false);
                    break;
                case "ausfall_laufend":
                    EchoCanceller.CreateDsp = () => new FailingDsp(500); // fails at 5 s
                    Scene(R16, R16, 12, 100, 0, -1, false, false);
                    break;
                case "off": aecOn = false; Scene(48000, 44100, 12, 100, 0, -1, false, false); break;
                case "ausgabe":
                    // the Gegenueber-Spur first, then the Eigene Spur in 0.5 s packets: the DSP
                    // runs 50 frames per packet, so the section cut (and its failure) happens
                    // inside the echo cancellation's processing
                    bigPackets = true;
                    Scene(R16, R16, 20, 100, 0, -1, false, false);
                    break;
                default: Console.Error.WriteLine("unknown scenario " + scenario); return 2;
            }

            var watch = System.Diagnostics.Stopwatch.StartNew();
            var cpu = System.Diagnostics.Process.GetCurrentProcess().TotalProcessorTime;
            Track[] tracks;
            try { tracks = Record(dir, aecOn); }
            catch (WriterException e)
            {
                // as Track.HandleError: one fatal "ausgabe" with the cause
                var cause = e.InnerException ?? e;
                Events.Error("ausgabe", "eigene: " + cause.GetType().Name + ": " + cause.Message, true, "eigene", 0);
                return 4;
            }
            m.Add("cpu_ms_per_s", (System.Diagnostics.Process.GetCurrentProcess().TotalProcessorTime - cpu).TotalMilliseconds / seconds);
            m.Add("wall_s", watch.Elapsed.TotalSeconds);

            short[] outEigene = Joined(dir, "eigene"), outGegenueber = Joined(dir, "gegenueber");
            Measure(scenario, m, outEigene, outGegenueber);
            Events.Emit(m);
            return 0;
        }

        // ------------------------------------------------------------ record
        static Track[] Record(string dir, bool aecOn)
        {
            Program.T0 = 0;
            var eigene = NewTrack("eigene", Wasapi.eCapture, micRate);
            var gegenueber = NewTrack("gegenueber", Wasapi.eRender, farRate);
            var tracks = new[] { eigene, gegenueber };
            Exception aecError = null;
            EchoCanceller aec = aecOn ? Program.StartAec(out aecError) : null;
            Program.CreateWriters(tracks, dir, 0, 10, aec);
            Events.Emit(new JObj { { "event", "gestartet" }, { "tracks", Program.DescribeTracks(tracks) } });
            if (aecError != null) Program.ReportAecError(aecError);

            int steps = (int)Math.Round(seconds * 100);
            if (bigPackets)
            {
                int fn = farRate / 100, mn = micRate / 2;
                for (int k = 0; k < steps; k++) gegenueber.Deliver(k / 100.0, Pcm(far, (long)k * fn, fn), fn, 0, false, false);
                for (int k = 0; k < steps / 50; k++) eigene.Deliver(k * 0.5, Pcm(mic, (long)k * mn, mn), mn, 0, false, false);
                return tracks;
            }
            double lastFar = 0;
            bool switched = false;
            for (int k = 0; k < steps; k++)
            {
                double t = k / 100.0;
                // Gegenueber-Spur first: as in the helper, it may also come later (pauses)
                if (!double.IsNaN(farSwitchAt) && gegenueber.Rate != farRateB && t >= farSwitchAt)
                {
                    gegenueber.Rate = farRateB;
                    gegenueber.ApplyDeviceChange(farRate, t);
                    gegenueber.Switches++;
                }
                bool farB2 = gegenueber.Rate != farRate;
                int fn = gegenueber.Rate / 100;
                long f0 = (long)k * fn;
                if (farAbsent == null || !farAbsent[f0])
                {
                    gegenueber.Deliver(t, Pcm(farB2 ? farB : far, f0, fn), fn, 0, false, false);
                    lastFar = t + 0.01;
                }
                else if (t - lastFar > 0.3) gegenueber.Writer.PadUntil(t - 0.2); // the watchdog
                if (!double.IsNaN(switchAt) && !switched && t >= switchAt)
                {
                    int oldRate = eigene.Rate;
                    eigene.Rate = micRateB;
                    eigene.ApplyDeviceChange(oldRate, t);
                    eigene.Switches++;
                    switched = true;
                }
                if (!switched)
                {
                    int mn = micRate / 100;
                    eigene.Deliver(t, Pcm(mic, (long)k * mn, mn), mn, 0, false, false);
                }
                else
                {
                    int mn = micRateB / 100;
                    eigene.Deliver(t, Pcm(micB, (long)k * mn, mn), mn, 0, false, false);
                }
            }
            gegenueber.Writer.PadUntil(seconds); gegenueber.Writer.Close();
            eigene.Writer.PadUntil(seconds); eigene.Writer.Close();
            Events.Emit(new JObj { { "event", "beendet" }, { "wall_seconds", seconds }, { "exit_code", 0 }, { "tracks", Program.Summary(tracks) } });
            return tracks;
        }

        static Track NewTrack(string name, int flow, int rate)
        {
            var ctor = typeof(Track).GetConstructor(BindingFlags.NonPublic | BindingFlags.Instance, null,
                new[] { typeof(string), typeof(int), typeof(int) }, null);
            var t = (Track)ctor.Invoke(new object[] { name, flow, 0 });
            t.Rate = rate;
            return t;
        }

        static short[] Pcm(float[] x, long from, int n)
        {
            var s = new short[n];
            for (int i = 0; i < n; i++) s[i] = Clip(from + i < x.Length ? x[from + i] : 0);
            return s;
        }

        static short Clip(double v) { return (short)Math.Max(-32768, Math.Min(32767, Math.Round(v))); }

        static short[] Joined(string dir, string track)
        {
            var files = new List<string>(Directory.GetFiles(dir, track + "-*.wav"));
            files.Sort(StringComparer.Ordinal);
            var all = new List<short>();
            foreach (var f in files)
            {
                byte[] b = File.ReadAllBytes(f);
                for (int i = 44; i + 1 < b.Length; i += 2) all.Add((short)(b[i] | (b[i + 1] << 8)));
            }
            return all.ToArray();
        }

        // ------------------------------------------------------------- scene
        // Far end from 0 s (or in turns with 10 s pauses), echo with delay
        // delayMs + driftMsPerMin * t (+43 ms from jumpAt), own voice from 15 s
        // (double talk) or in the pauses of the far end.
        static void Scene(int micR, int farR, double secs, double delayMs, double driftMsPerMin, double jumpAt, bool doubleTalk, bool pauses)
        {
            micRate = micR; farRate = farR; seconds = secs;
            far = Voice(1, 120, secs, FarDb, farR);
            near = new float[(int)(secs * micR)];
            if (doubleTalk || pauses) near = Voice(2, 130, secs, nearDb, micR);
            if (pauses)
            {
                // far end: 0-8, 18-26, 36-40 s; own voice in the pauses
                farAbsent = new bool[far.Length];
                for (int i = 0; i < far.Length; i++)
                {
                    double t = i / (double)farR;
                    bool farTalks = t < 8 || (t >= 18 && t < 26) || t >= 36;
                    if (!farTalks) { far[i] = 0; farAbsent[i] = true; }
                }
                // whole 10 ms packets
                for (int k = 0; k * (farR / 100) < far.Length; k++)
                {
                    int a = k * (farR / 100);
                    bool absent = farAbsent[a];
                    for (int i = a; i < Math.Min(far.Length, a + farR / 100); i++) { farAbsent[i] = absent; if (absent) far[i] = 0; }
                }
                for (int i = 0; i < near.Length; i++)
                {
                    double t = i / (double)micR;
                    if (!((t >= 9 && t < 17) || (t >= 27 && t < 35))) near[i] = 0;
                }
            }
            else if (doubleTalk) for (int i = 0; i < Math.Min(near.Length, 15 * micR); i++) near[i] = 0;
            double drift = driftMsPerMin / 60.0;
            echo = Echo(far, farR, micR, t => (delayMs + drift * t + (jumpAt >= 0 && t >= jumpAt ? 43 : 0)) / 1000.0, Room(7, 0.2, 0.25, micR), EchoDb);
            mic = Mix(echo, near, 11, micR);
        }

        // At t the microphone changes: other rate, other room, 150 ms, echo 3 dB louder.
        static void Switch(double t, int rateB)
        {
            switchAt = t; micRateB = rateB;
            echoB = Echo(far, farRate, rateB, x => 0.150, Room(8, 0.2, 0.25, rateB), EchoDb + 3);
            micB = Mix(echoB, new float[echoB.Length], 12, rateB);
        }

        static float[] Mix(float[] e, float[] n, int seed, int rate)
        {
            var noise = Noise(seed, e.Length, NoiseDb);
            var x = new float[e.Length];
            for (int i = 0; i < x.Length; i++) x[i] = e[i] + (i < n.Length ? n[i] : 0) + noise[i];
            return x;
        }

        static float[] Echo(float[] x, int rateIn, int rateOut, Func<double, double> delaySeconds, float[] room, double db)
        {
            var e = Convolve(Delay(x, rateIn, rateOut, delaySeconds), room);
            Normalize(e, db);
            return e;
        }

        // y[n] = x((n / rateOut - delay) * rateIn), windowed sinc (32 taps, 1024 phases)
        static float[] Delay(float[] x, int rateIn, int rateOut, Func<double, double> delaySeconds)
        {
            const int half = 16, phases = 1024;
            var table = new double[(phases + 1) * 2 * half];
            for (int p = 0; p <= phases; p++)
                for (int k = 0; k < 2 * half; k++)
                {
                    double d = k - half + 1 - p / (double)phases;
                    table[p * 2 * half + k] = Math.Abs(d) < 1e-12 ? 1 : (0.5 + 0.5 * Math.Cos(Math.PI * d / half)) * Math.Sin(Math.PI * d) / (Math.PI * d);
                }
            int n = (int)((long)x.Length * rateOut / rateIn);
            var y = new float[n];
            for (int i = 0; i < n; i++)
            {
                double tt = i / (double)rateOut;
                double pos = (tt - delaySeconds(tt)) * rateIn;
                long i0 = (long)Math.Floor(pos);
                int ph = (int)Math.Round((pos - i0) * phases);
                double s = 0;
                for (int k = 0; k < 2 * half; k++)
                {
                    long j = i0 - half + 1 + k;
                    if (j >= 0 && j < x.Length) s += x[j] * table[ph * 2 * half + k];
                }
                y[i] = (float)s;
            }
            return y;
        }

        // A speech-like voice (spike 0002 Signals.Voice) at any rate; harmonics by phasor powers.
        static float[] Voice(int seed, double f0, double secs, double rmsDb, int rate)
        {
            var rnd = new Random(seed);
            int n = (int)(secs * rate);
            var x = new float[n];
            int pos = (int)(rnd.NextDouble() * 0.3 * rate);
            while (pos < n)
            {
                double phrase = 1.0 + 2.0 * rnd.NextDouble();
                int end = Math.Min(n, pos + (int)(phrase * rate));
                while (pos < end)
                {
                    int len = (int)((0.08 + 0.22 * rnd.NextDouble()) * rate);
                    if (pos + len > n) len = n - pos;
                    if (rnd.NextDouble() < 0.25) Burst(x, pos, len, rnd, rate);
                    else Syllable(x, pos, len, f0 * (0.85 + 0.3 * rnd.NextDouble()), rnd, rate);
                    pos += len + (int)(0.01 * rnd.NextDouble() * rate);
                }
                pos += (int)((0.2 + 0.6 * rnd.NextDouble()) * rate);
            }
            Normalize(x, rmsDb);
            return x;
        }

        static double Envelope(int i, int len)
        {
            double t = i / (double)len;
            double a = Math.Min(1.0, Math.Min(t / 0.15, (1 - t) / 0.25));
            return 0.5 - 0.5 * Math.Cos(Math.PI * Math.Max(0, a));
        }

        static void Syllable(float[] x, int pos, int len, double f0, Random rnd, int rate)
        {
            double f1 = 300 + 500 * rnd.NextDouble(), f2 = 900 + 1400 * rnd.NextDouble();
            double glide = (rnd.NextDouble() - 0.5) * 0.3, amp = 0.5 + 0.5 * rnd.NextDouble();
            int harmonics = (int)(3800 / f0);
            var gain = new double[harmonics + 1]; var cr = new double[harmonics + 1]; var ci = new double[harmonics + 1];
            for (int h = 1; h <= harmonics; h++)
            {
                double f = h * f0;
                gain[h] = (1 / (1 + Sq((f - f1) / 120)) + 0.6 / (1 + Sq((f - f2) / 180)) + 0.02) / Math.Sqrt(h);
                double ph0 = 2 * Math.PI * rnd.NextDouble();
                cr[h] = Math.Cos(ph0); ci[h] = Math.Sin(ph0);
            }
            double ph = 0;
            for (int i = 0; i < len; i++)
            {
                double f = f0 * (1 + glide * i / len);
                ph += 2 * Math.PI * f / rate;
                double zr = Math.Cos(ph), zi = Math.Sin(ph), hr = 1, hi = 0, s = 0;
                for (int h = 1; h <= harmonics && h * f < 7800; h++)
                {
                    double t = hr * zr - hi * zi; hi = hr * zi + hi * zr; hr = t;
                    s += gain[h] * (hi * cr[h] + hr * ci[h]); // sin(h ph + ph0)
                }
                x[pos + i] += (float)(amp * Envelope(i, len) * s);
            }
        }

        static void Burst(float[] x, int pos, int len, Random rnd, int rate)
        {
            double fc = 3000 + 3000 * rnd.NextDouble(), r = Math.Pow(0.9, R16 / (double)rate);
            double c = 2 * r * Math.Cos(2 * Math.PI * fc / rate), y1 = 0, y2 = 0, amp = 0.15 + 0.15 * rnd.NextDouble();
            for (int i = 0; i < len; i++)
            {
                double w = rnd.NextDouble() * 2 - 1;
                double y = w + c * y1 - r * r * y2;
                y2 = y1; y1 = y;
                x[pos + i] += (float)(amp * Envelope(i, len) * y);
            }
        }

        static double Sq(double v) { return v * v; }

        static void Normalize(float[] x, double rmsDb)
        {
            double peak = 0;
            foreach (float v in x) peak = Math.Max(peak, Math.Abs(v));
            double sum = 0; long cnt = 0;
            foreach (float v in x) if (Math.Abs(v) > peak * 0.003) { sum += (double)v * v; cnt++; }
            if (cnt == 0) return;
            double k = 32768 * Math.Pow(10, rmsDb / 20) / Math.Sqrt(sum / cnt);
            for (int i = 0; i < x.Length; i++) x[i] = (float)(x[i] * k);
        }

        // Direct path plus an exponentially decaying noise tail (energy independent of the rate).
        static float[] Room(int seed, double t60, double tail, int rate)
        {
            var rnd = new Random(seed);
            var h = new float[(int)(tail * rate)];
            h[0] = 1f;
            double decay = Math.Log(1000) / (t60 * rate), a = 0.35 * Math.Sqrt(R16 / (double)rate);
            for (int i = (int)(0.002 * rate); i < h.Length; i++) h[i] = (float)(a * Gauss(rnd) * Math.Exp(-decay * i));
            return h;
        }

        static double Gauss(Random rnd)
        {
            double u1 = 1.0 - rnd.NextDouble(), u2 = rnd.NextDouble();
            return Math.Sqrt(-2 * Math.Log(u1)) * Math.Cos(2 * Math.PI * u2);
        }

        static float[] Noise(int seed, int n, double db)
        {
            var rnd = new Random(seed);
            double a = 32768 * Math.Pow(10, db / 20);
            var x = new float[n];
            for (int i = 0; i < n; i++) x[i] = (float)(a * Gauss(rnd));
            return x;
        }

        // Linear convolution (length of x), overlap-add with the helper's FFT.
        static float[] Convolve(float[] x, float[] h)
        {
            int nfft = Fft.N, step = nfft - h.Length + 1;
            var hr = new double[nfft]; var hi = new double[nfft];
            for (int i = 0; i < h.Length; i++) hr[i] = h[i];
            Fft.Transform(hr, hi, false);
            var y = new float[x.Length];
            var br = new double[nfft]; var bi = new double[nfft];
            for (int start = 0; start < x.Length; start += step)
            {
                Array.Clear(br, 0, nfft); Array.Clear(bi, 0, nfft);
                int cnt = Math.Min(step, x.Length - start);
                for (int i = 0; i < cnt; i++) br[i] = x[start + i];
                Fft.Transform(br, bi, false);
                for (int i = 0; i < nfft; i++)
                {
                    double r = br[i] * hr[i] - bi[i] * hi[i], im = br[i] * hi[i] + bi[i] * hr[i];
                    br[i] = r; bi[i] = im;
                }
                Fft.Transform(br, bi, true);
                for (int i = 0; i < nfft && start + i < y.Length; i++) y[start + i] += (float)(br[i] / nfft);
            }
            return y;
        }

        // ----------------------------------------------------------- metrics
        static void Measure(string scenario, JObj m, short[] outE, short[] outG)
        {
            switch (scenario)
            {
                case "daempfung":
                    m.Add("erle_db", Erle(outE, 15, 24.5)); m.Add("t20_s", Reach(outE, 0, 25, 20));
                    break;
                case "doppelsprechen":
                {
                    var near16 = To16(near, micRate);
                    m.Add("erle_far_only_db", Erle(outE, 10, 15));
                    m.Add("correlation", Corr(outE, near16, 15 * R16, (int)(seconds * R16)));
                    m.Add("correlation_raw", Corr(To16(mic, micRate), near16, 15 * R16, (int)(seconds * R16)));
                    OwnVoiceLoss(m, outE, near16, 15, seconds);
                    break;
                }
                case "drift":
                    m.Add("erle_20_30_db", Erle(outE, 20, 30));
                    m.Add("t20_after_jump_s", Reach(outE, 30, seconds, 20) - 30);
                    m.Add("erle_last_10_db", Erle(outE, seconds - 10, seconds - 0.5));
                    break;
                case "geraetewechsel":
                    m.Add("erle_before_db", Erle(outE, 10, 15));
                    m.Add("t20_after_switch_s", Reach(outE, switchAt, seconds, 20) - switchAt);
                    m.Add("erle_last_10_db", Erle(outE, seconds - 10, seconds - 0.5));
                    break;
                case "referenzpausen":
                {
                    var near16 = To16(near, micRate);
                    m.Add("correlation_pauses", Math.Min(Corr(outE, near16, 9 * R16, 17 * R16), Corr(outE, near16, 27 * R16, 35 * R16)));
                    m.Add("erle_after_pause_db", Erle(outE, 19, 26));
                    break;
                }
                case "ausfall_start":
                case "off":
                    m.Add("eigene_identical", Same(outE, mic, 0));
                    m.Add("gegenueber_identical", Same(outG, far, 0));
                    break;
                case "ausfall_laufend":
                    m.Add("erle_before_db", Erle(outE, 3, 5));
                    m.Add("raw_after_failure", Same(outE, mic, 5 * R16));
                    break;
            }
        }

        static short[] To16(float[] x, int rate)
        {
            var pcm = Pcm(x, 0, x.Length);
            var rs = new Resampler(rate);
            int n = rs.Process(pcm, 0, pcm.Length);
            var y = new short[n];
            Array.Copy(rs.Output, y, n);
            return y;
        }

        // output == input (written as PCM) from sample `from` on, over the whole input
        static bool Same(short[] got, float[] x, int from)
        {
            if (got.Length != x.Length) return false;
            for (int i = from; i < x.Length; i++) if (got[i] != Clip(x[i])) return false;
            return true;
        }

        // mean square of x (any rate) over [a, b) seconds
        static double Ms(float[] x, int rate, double a, double b)
        {
            int i0 = (int)Math.Round(a * rate), i1 = Math.Min(x.Length, (int)Math.Round(b * rate));
            double e = 0;
            for (int i = i0; i < i1; i++) e += (double)x[i] * x[i];
            return i1 > i0 ? e / (i1 - i0) : 0;
        }

        static double Ms(short[] x, double a, double b)
        {
            int i0 = (int)Math.Round(a * R16), i1 = Math.Min(x.Length, (int)Math.Round(b * R16));
            double e = 0;
            for (int i = i0; i < i1; i++) e += (double)x[i] * x[i];
            return i1 > i0 ? e / (i1 - i0) : 0;
        }

        static float[] MicAt(double t) { return !double.IsNaN(switchAt) && t >= switchAt ? micB : mic; }
        static float[] EchoAt(double t) { return !double.IsNaN(switchAt) && t >= switchAt ? echoB : echo; }
        static int RateAt(double t) { return !double.IsNaN(switchAt) && t >= switchAt ? micRateB : micRate; }

        // 0.5 s windows in [from, to) with only the far end audible (as Bench.FarOnlyWindows)
        static IEnumerable<double> FarOnlyWindows(double from, double to)
        {
            for (double a = from; a + 0.5 <= to + 1e-9; a += 0.5)
            {
                double mid = a + 0.25;
                var e = EchoAt(mid);
                int r = RateAt(mid);
                if (Ms(near, micRate, a, a + 0.5) > 0) continue;
                if (Ms(e, r, a, a + 0.5) < 0.1 * MeanMs(e, r)) continue;
                yield return a;
            }
        }

        static readonly Dictionary<float[], double> meanMs = new Dictionary<float[], double>();
        static double MeanMs(float[] e, int r)
        {
            double v;
            if (!meanMs.TryGetValue(e, out v)) meanMs[e] = v = Ms(e, r, 0, e.Length / (double)r);
            return v;
        }

        static double Erle(short[] y, double from, double to)
        {
            double micE = 0, outE = 0;
            foreach (double a in FarOnlyWindows(from, to))
            {
                micE += Ms(MicAt(a + 0.25), RateAt(a + 0.25), a, a + 0.5);
                outE += Ms(y, a, a + 0.5);
            }
            return micE > 0 ? 10 * Math.Log10(micE / Math.Max(outE, 1e-9)) : double.NaN;
        }

        static double Reach(short[] y, double from, double to, double db)
        {
            foreach (double a in FarOnlyWindows(from, to))
                if (10 * Math.Log10(Ms(MicAt(a + 0.25), RateAt(a + 0.25), a, a + 0.5) / Math.Max(Ms(y, a, a + 0.5), 1e-9)) >= db) return a;
            return double.NaN;
        }

        static double Corr(short[] y, short[] x, int a, int b)
        {
            double sx = 0, sy = 0, sxx = 0, syy = 0, sxy = 0; long n = 0;
            for (int i = a; i < b && i < y.Length && i < x.Length; i++)
            {
                double u = x[i], v = y[i];
                sx += u; sy += v; sxx += u * u; syy += v * v; sxy += u * v; n++;
            }
            double cov = sxy - sx * sy / n, vx = sxx - sx * sx / n, vy = syy - sy * sy / n;
            return cov / Math.Sqrt(Math.Max(vx * vy, 1e-30));
        }

        // Window-wise loss of the own voice (as Bench.OwnVoiceLoss): 100 ms windows in
        // which own voice and echo are at most 14 dB under their nominal level.
        static void OwnVoiceLoss(JObj m, short[] y, short[] near16, double from, double to)
        {
            double nearThr = Sq(32768 * Math.Pow(10, (nearDb - 14) / 20)), echoThr = Sq(32768 * Math.Pow(10, (EchoDb - 14) / 20));
            var gains = new List<double>();
            for (double a = from; a + 0.1 <= to + 1e-9; a += 0.1)
            {
                int i0 = (int)Math.Round(a * R16), i1 = i0 + R16 / 10;
                if (i1 > y.Length || i1 > near16.Length) break;
                double sxx = 0, sxy = 0;
                for (int i = i0; i < i1; i++) { sxx += (double)near16[i] * near16[i]; sxy += (double)near16[i] * y[i]; }
                if (sxx / (i1 - i0) < nearThr || Ms(echo, micRate, a, a + 0.1) < echoThr) continue;
                gains.Add(20 * Math.Log10(Math.Max(sxy / sxx, 1e-6)));
            }
            gains.Sort();
            m.Add("dt_windows", gains.Count);
            m.Add("loss_over_6db_pct", 100.0 * gains.FindAll(g => g < -6).Count / Math.Max(1, gains.Count));
            m.Add("loss_over_10db_pct", 100.0 * gains.FindAll(g => g < -10).Count / Math.Max(1, gains.Count));
            m.Add("p5_db", gains.Count > 0 ? gains[(int)Math.Min(gains.Count - 1, 0.05 * gains.Count)] : double.NaN);
        }
    }
}
