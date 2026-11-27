// Offset and drift tracking of the echo cancellation (ADR 0006; prototype
// docs/spikes/0002-echounterdrueckung/DelayTracker.cs). GCC-PHAT between the
// last 2 s of the microphone and the reference finds the echo delay (0-400 ms;
// the earliest peak of at least half the maximum, i.e. the direct path rather
// than a strong reflection; sub-sample by parabolic interpolation). A line
// fitted to the estimates since the last jump gives delay and drift; two
// agreeing estimates more than 2 ms off the line are a jump and restart the
// line. The reference is then delayed per sample (windowed sinc) so that the
// echo sits 10 ms behind it. Causal: the delay of a frame only uses estimates
// from data before it.
//
// Cost (the prototype needed ~3 % of a core): microphone and reference share
// one complex FFT (two real signals packed as real and imaginary part), so an
// estimate takes two FFTs of 65536 points instead of three, with precomputed
// twiddles; a quiet reference skips the FFTs. Estimates run every second until
// the line has five points and while an estimate is off the line (a jump has
// to be confirmed), otherwise every 2 s (ADR 0006 allows less often; every
// 3 s delayed the recovery after a jump from 4 to 7 s in the synthetic test).
using System;
using System.Collections.Generic;

namespace VoxaCapture
{
    // Iterative radix-2 complex FFT of Fft.N points, unscaled both ways.
    static class Fft
    {
        public const int N = 65536;
        static readonly double[] cos = new double[N / 2], sin = new double[N / 2];
        static readonly int[] rev = new int[N];

        static Fft()
        {
            for (int k = 0; k < N / 2; k++) { cos[k] = Math.Cos(2 * Math.PI * k / N); sin[k] = Math.Sin(2 * Math.PI * k / N); }
            for (int i = 1, j = 0; i < N; i++)
            {
                int bit = N >> 1;
                for (; (j & bit) != 0; bit >>= 1) j ^= bit;
                j ^= bit;
                rev[i] = j;
            }
        }

        public static void Transform(double[] re, double[] im, bool inverse)
        {
            for (int i = 1; i < N; i++)
            {
                int j = rev[i];
                if (i < j) { double t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
            }
            double sign = inverse ? 1 : -1;
            for (int len = 2; len <= N; len <<= 1)
            {
                int half = len >> 1, step = N / len;
                for (int i = 0; i < N; i += len)
                    for (int j = 0, k = 0; j < half; j++, k += step)
                    {
                        double wr = cos[k], wi = sign * sin[k];
                        int a = i + j, b = a + half;
                        double tr = re[b] * wr - im[b] * wi, ti = re[b] * wi + im[b] * wr;
                        re[b] = re[a] - tr; im[b] = im[a] - ti;
                        re[a] += tr; im[a] += ti;
                    }
            }
        }
    }

    class DelayTracker
    {
        public const int Rate = 16000, Win = 2 * Rate, MaxLag = 400 * Rate / 1000;
        const int Nfft = Fft.N, FitMin = 5, FastEvery = Rate, SlowEvery = 2 * Rate;
        const double TargetMs = 10, JumpMs = 2, AgreeMs = 1, MinPeakRatio = 6, FitSeconds = 120, OnsetRatio = 0.5;

        readonly List<double[]> line = new List<double[]>();    // (t seconds, delay ms) since the last jump
        readonly List<double[]> pending = new List<double[]>(); // estimates off the line
        readonly double[] re = new double[Nfft], im = new double[Nfft];
        long nextAt;

        public double A = double.NaN, B; // delay ms = A + B * t (t: seconds on the timeline)
        public int Jumps;

        public DelayTracker() { Reset(0); }

        // Discards all estimates; the first new one uses data from at on.
        public void Reset(long at)
        {
            line.Clear(); pending.Clear();
            A = double.NaN; B = 0;
            nextAt = at + Win + MaxLag;
        }

        public bool Due(long p) { return p >= nextAt; }

        // One estimate at timeline index p from mic[p - Win, p) and
        // reference[p - Win - MaxLag, p). Returns true on a jump.
        public bool Update(long p, short[] mic, short[] reference)
        {
            double d;
            bool ok = Gcc(mic, reference, out d), jump = false;
            if (ok)
            {
                double t = p / (double)Rate;
                double pred = double.IsNaN(A) ? d : A + B * t;
                if (Math.Abs(d - pred) <= JumpMs) { line.Add(new[] { t, d }); pending.Clear(); }
                else
                {
                    pending.Add(new[] { t, d });
                    if (pending.Count > 2) pending.RemoveAt(0);
                    if (pending.Count == 2 && Math.Abs(pending[1][1] - pending[0][1]) <= AgreeMs)
                    {
                        jump = true; Jumps++;
                        line.Clear(); line.AddRange(pending); pending.Clear();
                    }
                }
                while (line.Count > 0 && line[0][0] < t - FitSeconds) line.RemoveAt(0);
                Fit();
            }
            nextAt = p + (ok && pending.Count == 0 && line.Count >= FitMin ? SlowEvery : FastEvery);
            return jump;
        }

        // Echo delay in ms at timeline index n (NaN before the first estimate).
        public double DelayMs(long n) { return A + B * n / Rate; }

        // Delay of the reference in samples at timeline index n: the echo sits
        // TargetMs behind it; 0 before the first estimate.
        public double ShiftSamples(long n)
        {
            if (double.IsNaN(A)) return 0;
            return Math.Max(0, Math.Min(Rate, (DelayMs(n) - TargetMs) * Rate / 1000.0));
        }

        // Least squares line; fewer than FitMin points: the last one, no drift.
        void Fit()
        {
            int n = line.Count;
            if (n == 0) { A = double.NaN; B = 0; return; }
            if (n < FitMin) { A = line[n - 1][1]; B = 0; return; }
            double st = 0, sd = 0, stt = 0, std = 0;
            foreach (var p in line) { st += p[0]; sd += p[1]; stt += p[0] * p[0]; std += p[0] * p[1]; }
            double den = n * stt - st * st;
            B = den > 1e-9 ? (n * std - st * sd) / den : 0;
            A = (sd - B * st) / n;
        }

        // GCC-PHAT; delay in ms, false if the reference is too quiet or the peak unclear.
        bool Gcc(short[] mic, short[] reference, out double delayMs)
        {
            delayMs = 0;
            int active = 0;
            for (int i = 0; i < Win + MaxLag; i++) if (Math.Abs((int)reference[i]) > 300) active++;
            if (active < Win / 4) return false; // far end too quiet in this window
            Array.Clear(re, 0, Nfft); Array.Clear(im, 0, Nfft);
            for (int i = 0; i < Win; i++) re[i] = mic[i];
            for (int i = 0; i < Win + MaxLag; i++) im[i] = reference[i];
            Fft.Transform(re, im, false);
            // split the packed spectra: M = (Z[k] + conj Z[-k]) / 2, R = (Z[k] - conj Z[-k]) / 2i;
            // cross spectrum C = M conj(R), Hermitian, then PHAT weighting
            double mean = 0;
            for (int k = 0; k <= Nfft / 2; k++)
            {
                int kk = (Nfft - k) & (Nfft - 1);
                double zr = re[k], zi = im[k], wr = re[kk], wi = im[kk];
                double mr = (zr + wr) / 2, mi = (zi - wi) / 2;
                double rr = (zi + wi) / 2, ri = -(zr - wr) / 2;
                double cr = mr * rr + mi * ri, ci = mi * rr - mr * ri;
                re[k] = cr; im[k] = ci; re[kk] = cr; im[kk] = -ci;
                double mag = Math.Sqrt(cr * cr + ci * ci);
                mean += k == 0 || k == Nfft / 2 ? mag : 2 * mag;
            }
            mean /= Nfft;
            for (int k = 0; k < Nfft; k++)
            {
                double mag = Math.Sqrt(re[k] * re[k] + im[k] * im[k]) + 1e-3 * mean;
                re[k] /= mag; im[k] /= mag;
            }
            Fft.Transform(re, im, true);
            // mic[i] ~ ref[i - L]: lag L sits at index (L - MaxLag) mod Nfft (the reference starts MaxLag earlier)
            int best = -1; double bestV = double.MinValue, sumAbs = 0;
            for (int lag = 0; lag <= MaxLag; lag++)
            {
                double v = re[Idx(lag - MaxLag)];
                sumAbs += Math.Abs(v);
                if (v > bestV) { bestV = v; best = lag; }
            }
            if (bestV < MinPeakRatio * sumAbs / (MaxLag + 1)) return false;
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
            delayMs = (best + frac) * 1000.0 / Rate;
            return true;
        }

        static int Idx(int i) { return i & (Nfft - 1); }
    }

    // Per-sample fractional delay: windowed sinc, 32 taps, from a table of 1024 phases.
    static class FractionalDelay
    {
        public const int Half = 16;
        const int Phases = 1024, Taps = 2 * Half;
        static readonly float[] table = Build();

        static float[] Build()
        {
            var t = new float[(Phases + 1) * Taps];
            for (int p = 0; p <= Phases; p++)
            {
                double f = p / (double)Phases;
                for (int k = 0; k < Taps; k++)
                {
                    double d = k - Half + 1 - f;
                    double w = 0.5 + 0.5 * Math.Cos(Math.PI * d / Half);
                    t[p * Taps + k] = (float)(Math.Abs(d) < 1e-12 ? 1 : w * Math.Sin(Math.PI * d) / (Math.PI * d));
                }
            }
            return t;
        }

        // dst[i] = x(n0 + i - shift[i]) for i < count, where x[j] = src[j - srcStart];
        // src has to cover Half samples around every position.
        public static void Apply(short[] src, long srcStart, long n0, double[] shift, int count, short[] dst)
        {
            for (int i = 0; i < count; i++)
            {
                double t = n0 + i - shift[i];
                long i0 = (long)Math.Floor(t);
                int p = (int)Math.Round((t - i0) * Phases);
                int b = (int)(i0 - Half + 1 - srcStart), o = p * Taps;
                double s = 0;
                for (int k = 0; k < Taps; k++) s += src[b + k] * table[o + k];
                dst[i] = (short)Math.Max(-32768, Math.Min(32767, Math.Round(s)));
            }
        }
    }
}
