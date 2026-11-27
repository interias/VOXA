// Synthetic test signals for the AEC spike: speech-like voices (amplitude-
// modulated harmonics with formants, some noise bursts, pauses), a synthetic
// room (direct path plus exponentially decaying noise tail) and a time-varying
// delay for drift and offset jumps. No real recordings, no downloads.
using System;

namespace AecSpike
{
    static class Signals
    {
        public const int Rate = 16000;

        // A speech-like voice: phrases of 1-3 s made of syllables (80-300 ms,
        // harmonics of a gliding f0 shaped by two formants, about 1 in 4 a
        // noise burst), separated by pauses. RMS over the active part = rmsDb dBFS.
        public static float[] Voice(int seed, double f0, double seconds, double rmsDb, double pauseMin, double pauseMax)
        {
            var rnd = new Random(seed);
            int n = (int)(seconds * Rate);
            var x = new float[n];
            int pos = (int)(rnd.NextDouble() * 0.3 * Rate);
            while (pos < n)
            {
                double phrase = 1.0 + 2.0 * rnd.NextDouble();
                int end = Math.Min(n, pos + (int)(phrase * Rate));
                while (pos < end)
                {
                    int len = (int)((0.08 + 0.22 * rnd.NextDouble()) * Rate);
                    if (pos + len > n) len = n - pos;
                    if (rnd.NextDouble() < 0.25) Burst(x, pos, len, rnd);
                    else Syllable(x, pos, len, f0 * (0.85 + 0.3 * rnd.NextDouble()), rnd);
                    pos += len + (int)(0.01 * rnd.NextDouble() * Rate);
                }
                pos += (int)((pauseMin + (pauseMax - pauseMin) * rnd.NextDouble()) * Rate);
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

        static void Syllable(float[] x, int pos, int len, double f0, Random rnd)
        {
            double f1 = 300 + 500 * rnd.NextDouble(), f2 = 900 + 1400 * rnd.NextDouble();
            double glide = (rnd.NextDouble() - 0.5) * 0.3, amp = 0.5 + 0.5 * rnd.NextDouble();
            int harmonics = (int)(3800 / f0);
            var gain = new double[harmonics + 1];
            var phase = new double[harmonics + 1];
            for (int h = 1; h <= harmonics; h++)
            {
                double f = h * f0;
                gain[h] = (1 / (1 + Sq((f - f1) / 120)) + 0.6 / (1 + Sq((f - f2) / 180)) + 0.02) / Math.Sqrt(h);
                phase[h] = 2 * Math.PI * rnd.NextDouble();
            }
            double ph = 0;
            for (int i = 0; i < len; i++)
            {
                double f = f0 * (1 + glide * i / len);
                ph += 2 * Math.PI * f / Rate;
                double s = 0;
                for (int h = 1; h <= harmonics && h * f < 7800; h++) s += gain[h] * Math.Sin(h * ph + phase[h]);
                x[pos + i] += (float)(amp * Envelope(i, len) * s);
            }
        }

        // Band-limited noise (fricative-like), two-pole resonator around 3-6 kHz.
        static void Burst(float[] x, int pos, int len, Random rnd)
        {
            double fc = 3000 + 3000 * rnd.NextDouble(), r = 0.9;
            double c = 2 * r * Math.Cos(2 * Math.PI * fc / Rate), y1 = 0, y2 = 0, amp = 0.15 + 0.15 * rnd.NextDouble();
            for (int i = 0; i < len; i++)
            {
                double w = rnd.NextDouble() * 2 - 1;
                double y = w + c * y1 - r * r * y2;
                y2 = y1; y1 = y;
                x[pos + i] += (float)(amp * Envelope(i, len) * y);
            }
        }

        static double Sq(double v) { return v * v; }

        // Scales x so that the RMS of its active samples (|x| above -50 dB of the peak) is rmsDb dBFS.
        public static void Normalize(float[] x, double rmsDb)
        {
            double peak = 0;
            foreach (float v in x) peak = Math.Max(peak, Math.Abs(v));
            double sum = 0; long cnt = 0;
            foreach (float v in x) if (Math.Abs(v) > peak * 0.003) { sum += (double)v * v; cnt++; }
            if (cnt == 0) return;
            double k = 32768 * Math.Pow(10, rmsDb / 20) / Math.Sqrt(sum / cnt);
            for (int i = 0; i < x.Length; i++) x[i] = (float)(x[i] * k);
        }

        // Room impulse response without the bulk delay: direct path at 0 plus an
        // exponentially decaying noise tail (T60 = t60 seconds, length tailSeconds).
        public static float[] Room(int seed, double t60, double tailSeconds)
        {
            var rnd = new Random(seed);
            int n = (int)(tailSeconds * Rate);
            var h = new float[n];
            h[0] = 1f;
            double decay = Math.Log(1000) / (t60 * Rate); // -60 dB after t60
            for (int i = (int)(0.002 * Rate); i < n; i++)
                h[i] = (float)(0.35 * Gauss(rnd) * Math.Exp(-decay * i));
            return h;
        }

        public static double Gauss(Random rnd)
        {
            double u1 = 1.0 - rnd.NextDouble(), u2 = rnd.NextDouble();
            return Math.Sqrt(-2 * Math.Log(u1)) * Math.Cos(2 * Math.PI * u2);
        }

        // y[n] = x[n - delay(n)] with a time-varying delay in samples
        // (windowed-sinc interpolation, 32 taps).
        public static float[] Delay(float[] x, Func<int, double> delaySamples)
        {
            const int half = 16;
            var y = new float[x.Length];
            for (int n = 0; n < y.Length; n++)
            {
                double t = n - delaySamples(n);
                int i0 = (int)Math.Floor(t);
                double frac = t - i0;
                if (frac < 1e-9)
                {
                    if (i0 >= 0 && i0 < x.Length) y[n] = x[i0];
                    continue;
                }
                double s = 0;
                for (int k = -half + 1; k <= half; k++)
                {
                    int i = i0 + k;
                    if (i < 0 || i >= x.Length) continue;
                    double d = k - frac;
                    double w = 0.5 + 0.5 * Math.Cos(Math.PI * d / half);
                    s += x[i] * w * Math.Sin(Math.PI * d) / (Math.PI * d);
                }
                y[n] = (float)s;
            }
            return y;
        }

        // Linear convolution y = x * h (length of x), FFT overlap-add.
        public static float[] Convolve(float[] x, float[] h)
        {
            int nfft = 1;
            while (nfft < 4 * h.Length) nfft <<= 1;
            int step = nfft - h.Length + 1;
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

        public static float[] Noise(int seed, int n, double rmsDb)
        {
            var rnd = new Random(seed);
            double a = 32768 * Math.Pow(10, rmsDb / 20);
            var x = new float[n];
            for (int i = 0; i < n; i++) x[i] = (float)(a * Gauss(rnd));
            return x;
        }

        public static short[] ToPcm(float[] x)
        {
            var s = new short[x.Length];
            for (int i = 0; i < x.Length; i++) s[i] = (short)Math.Max(-32768, Math.Min(32767, Math.Round(x[i])));
            return s;
        }
    }

    // Iterative radix-2 complex FFT (unscaled both ways).
    static class Fft
    {
        public static void Transform(double[] re, double[] im, bool inverse)
        {
            int n = re.Length;
            for (int i = 1, j = 0; i < n; i++)
            {
                int bit = n >> 1;
                for (; (j & bit) != 0; bit >>= 1) j ^= bit;
                j ^= bit;
                if (i < j) { double t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
            }
            for (int len = 2; len <= n; len <<= 1)
            {
                double ang = 2 * Math.PI / len * (inverse ? 1 : -1);
                double wr = Math.Cos(ang), wi = Math.Sin(ang);
                for (int i = 0; i < n; i += len)
                {
                    double cr = 1, ci = 0;
                    for (int j = 0; j < len / 2; j++)
                    {
                        int a = i + j, b = a + len / 2;
                        double tr = re[b] * cr - im[b] * ci, ti = re[b] * ci + im[b] * cr;
                        re[b] = re[a] - tr; im[b] = im[a] - ti;
                        re[a] += tr; im[a] += ti;
                        double ncr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = ncr;
                    }
                }
            }
        }
    }
}
