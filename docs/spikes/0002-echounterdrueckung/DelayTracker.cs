// Offset and drift tracking in the helper (variant "Helfer misst den Versatz"):
// every second, GCC-PHAT between the last 2 s of the microphone and the
// reference finds the echo delay (0-400 ms; the earliest peak of at least half
// the maximum, i.e. the direct path rather than a strong reflection; sub-sample
// by parabolic interpolation). A line fitted to the estimates since the last
// jump gives offset and drift; two agreeing estimates more than 2 ms off the
// line are a jump and restart the fit. The reference is then delayed per sample
// (windowed sinc) so that the echo always sits Target ms behind it, and the
// wrapped AEC only has to model the room. Causal: the shift for a block uses
// only estimates from data before it.
using System;
using System.Collections.Generic;

namespace AecSpike
{
    class TrackedAec : IAec
    {
        const int R = Signals.Rate, Hop = R, Win = 2 * R, MaxLag = 400 * R / 1000, Nfft = 65536;
        const double TargetMs = 10, JumpMs = 2, MinPeakRatio = 6, FitSeconds = 120, OnsetRatio = 0.5;
        const int JumpConfirm = 2;
        readonly IAec inner;
        // restartOnJump: the wrapped AEC starts afresh where a jump restarts the line,
        // as if it were created anew (a jump usually means a new echo path)
        readonly bool restartOnJump;
        public string Name { get { return inner.Name + " + Nachführung" + (restartOnJump ? ", Neustart bei Sprung" : ""); } }

        // results of the last run
        public int Estimates, Jumps;
        public double DriftMsPerMin;

        public TrackedAec(IAec inner, bool restartOnJump = false) { this.inner = inner; this.restartOnJump = restartOnJump; }

        public short[] Process(short[] mic, short[] reference)
        {
            var shift = new double[mic.Length]; // reference delay in samples, per sample
            var est = new List<double[]>();     // (t seconds, delay ms) since the last jump
            var pending = new List<double[]>(); // estimates off the line
            Estimates = 0; Jumps = 0; DriftMsPerMin = 0;
            var restarts = new List<int>();      // first sample after each jump
            double a = double.NaN, b = 0;        // delay ms = a + b * t
            var re = new double[Nfft]; var im = new double[Nfft]; var re2 = new double[Nfft]; var im2 = new double[Nfft];
            for (int t0 = 0; t0 < mic.Length; t0 += Hop)
            {
                // estimate from [t0 - Win, t0)
                if (t0 >= Win + MaxLag)
                {
                    double d;
                    if (Gcc(mic, reference, t0, re, im, re2, im2, out d))
                    {
                        Estimates++;
                        double t = t0 / (double)R;
                        double pred = double.IsNaN(a) ? d : a + b * t;
                        if (Math.Abs(d - pred) <= JumpMs) { est.Add(new[] { t, d }); pending.Clear(); }
                        else
                        {
                            pending.Add(new[] { t, d });
                            int c = pending.Count;
                            if (c >= JumpConfirm && Math.Abs(pending[c - 1][1] - pending[c - JumpConfirm][1]) <= 1
                                && Math.Abs(pending[c - 2][1] - pending[c - JumpConfirm][1]) <= 1)
                            {
                                if (!double.IsNaN(a)) { Jumps++; restarts.Add(t0); }
                                est.Clear(); est.AddRange(pending.GetRange(c - JumpConfirm, JumpConfirm)); pending.Clear();
                            }
                        }
                        while (est.Count > 0 && est[0][0] < t - FitSeconds) est.RemoveAt(0);
                        Fit(est, out a, out b);
                    }
                }
                double target = TargetMs;
                for (int n = t0; n < Math.Min(mic.Length, t0 + Hop); n++)
                    shift[n] = double.IsNaN(a) ? 0 : Math.Max(0, (a + b * n / (double)R - target) * R / 1000.0);
            }
            DriftMsPerMin = b * 60;
            var refPcm = Signals.ToPcm(Signals.Delay(ToFloat(reference), n => shift[n]));
            if (!restartOnJump || restarts.Count == 0) return inner.Process(mic, refPcm);
            var y = new short[mic.Length];
            restarts.Add(mic.Length);
            for (int k = 0, from = 0; k < restarts.Count; from = restarts[k++])
            {
                int len = restarts[k] - from;
                var m = new short[len]; var r = new short[len];
                Array.Copy(mic, from, m, 0, len); Array.Copy(refPcm, from, r, 0, len);
                Array.Copy(inner.Process(m, r), 0, y, from, len);
            }
            return y;
        }

        static float[] ToFloat(short[] x) { var f = new float[x.Length]; for (int i = 0; i < x.Length; i++) f[i] = x[i]; return f; }

        // Least squares line through (t, d); one point: constant.
        static void Fit(List<double[]> pts, out double a, out double b)
        {
            if (pts.Count == 0) { a = double.NaN; b = 0; return; }
            if (pts.Count < 5) { a = pts[pts.Count - 1][1]; b = 0; return; }
            double st = 0, sd = 0, stt = 0, std = 0; int n = pts.Count;
            foreach (var p in pts) { st += p[0]; sd += p[1]; stt += p[0] * p[0]; std += p[0] * p[1]; }
            double den = n * stt - st * st;
            b = den > 1e-9 ? (n * std - st * sd) / den : 0;
            a = (sd - b * st) / n;
        }

        // GCC-PHAT of mic[t0-Win, t0) against reference[t0-Win-MaxLag, t0): delay in ms.
        static bool Gcc(short[] mic, short[] reference, int t0, double[] re, double[] im, double[] re2, double[] im2, out double delayMs)
        {
            delayMs = 0;
            Array.Clear(re, 0, Nfft); Array.Clear(im, 0, Nfft); Array.Clear(re2, 0, Nfft); Array.Clear(im2, 0, Nfft);
            double refE = 0; int active = 0;
            for (int i = 0; i < Win; i++) re[i] = mic[t0 - Win + i];
            for (int i = 0; i < Win + MaxLag; i++)
            {
                double v = reference[t0 - Win - MaxLag + i];
                re2[i] = v; refE += v * v;
                if (Math.Abs(v) > 300) active++;
            }
            if (active < Win / 4) return false; // far end too quiet in this window
            Fft.Transform(re, im, false);
            Fft.Transform(re2, im2, false);
            double mean = 0;
            for (int k = 0; k < Nfft; k++)
            {
                // cross spectrum mic * conj(ref), PHAT weighting
                double cr = re[k] * re2[k] + im[k] * im2[k], ci = im[k] * re2[k] - re[k] * im2[k];
                double mag = Math.Sqrt(cr * cr + ci * ci);
                mean += mag;
                re[k] = cr; im[k] = ci;
            }
            mean /= Nfft;
            for (int k = 0; k < Nfft; k++)
            {
                double mag = Math.Sqrt(re[k] * re[k] + im[k] * im[k]) + 1e-3 * mean;
                re[k] /= mag; im[k] /= mag;
            }
            Fft.Transform(re, im, true);
            // mic[i] ~ ref[i - L]: lag L sits at index (L - MaxLag) mod Nfft (ref segment starts MaxLag earlier)
            int best = -1; double bestV = double.MinValue, sumAbs = 0;
            for (int lag = 0; lag <= MaxLag; lag++)
            {
                double v = re[Idx(lag - MaxLag)];
                sumAbs += Math.Abs(v);
                if (v > bestV) { bestV = v; best = lag; }
            }
            double meanAbs = sumAbs / (MaxLag + 1);
            if (bestV < MinPeakRatio * meanAbs) return false;
            // direct path: the earliest local maximum of at least OnsetRatio of the peak
            for (int lag = 1; lag < best; lag++)
            {
                double v = re[Idx(lag - MaxLag)];
                if (v >= OnsetRatio * bestV && v >= re[Idx(lag - 1 - MaxLag)] && v >= re[Idx(lag + 1 - MaxLag)]) { best = lag; bestV = v; break; }
            }
            double frac = 0;
            if (best > 0 && best < MaxLag)
            {
                double l = re[Idx(best - 1 - MaxLag)], r = re[Idx(best + 1 - MaxLag)];
                double den = l - 2 * bestV + r;
                if (Math.Abs(den) > 1e-12) frac = 0.5 * (l - r) / den;
            }
            delayMs = (best + frac) * 1000.0 / R;
            return true;
        }

        static int Idx(int i) { return ((i % Nfft) + Nfft) % Nfft; }
    }
}
