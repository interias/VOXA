// Streaming resampler to 16 kHz mono for the echo cancellation (ADR 0006).
// Windowed-sinc (Hann) low-pass at 7.2 kHz (0.45 of the input rate when
// upsampling), evaluated from a polyphase table. Output sample k lies at input
// position x0 + k * inRate / 16000 exactly, so the output keeps the timing of
// the input; it is returned once the input reaches the end of its kernel
// (HalfWidth output periods later). 16 kHz input passes through unchanged.
using System;

namespace VoxaCapture
{
    class Resampler
    {
        public const int OutRate = 16000;
        const double Cutoff = 7200;  // Hz
        const int HalfWidth = 24;    // kernel half-width in output periods (in input samples when upsampling)
        const int MaxPhases = 4096;  // beyond this the fractional position is rounded

        public readonly int InRate;
        public long InputCount;      // samples fed so far
        public long OutputCount;     // samples returned so far
        public short[] Output = new short[OutRate / 10];

        readonly bool passThrough;
        readonly int half, taps, phases;
        readonly float[] table;      // phases x taps
        long pos;                    // input position of the next output, times OutRate
        float[] buf = new float[0];  // input samples from bufStart on
        long bufStart;
        int bufLen;

        // x0: input position (in input samples, >= 0) of the first output sample.
        public Resampler(int inRate, double x0 = 0)
        {
            InRate = inRate;
            passThrough = inRate == OutRate;
            if (passThrough) return;
            int g = Gcd(inRate, OutRate);
            phases = Math.Min(OutRate / g, MaxPhases);
            int step = OutRate / phases; // grid of the start position, exact when not rounded
            pos = (long)Math.Round(Math.Max(0, x0) * OutRate / step) * step;
            half = inRate > OutRate ? (int)Math.Ceiling(HalfWidth * inRate / (double)OutRate) : HalfWidth;
            taps = 2 * half;
            double fc = Math.Min(Cutoff, 0.45 * inRate) / inRate; // cycles per input sample
            table = new float[phases * taps];
            for (int p = 0; p < phases; p++)
            {
                double f = p / (double)phases, sum = 0;
                var h = new double[taps];
                for (int t = 0; t < taps; t++)
                {
                    double d = t - half + 1 - f;
                    double w = Math.Abs(d) >= half ? 0 : 0.5 + 0.5 * Math.Cos(Math.PI * d / half);
                    double x = 2 * fc * d;
                    h[t] = w * (Math.Abs(x) < 1e-12 ? 1 : Math.Sin(Math.PI * x) / (Math.PI * x));
                    sum += h[t];
                }
                for (int t = 0; t < taps; t++) table[p * taps + t] = (float)(h[t] / sum); // DC gain 1
            }
            // silence before the first input sample
            bufStart = -taps;
            buf = new float[4 * taps + OutRate];
            bufLen = taps;
        }

        static int Gcd(int a, int b) { while (b != 0) { int t = a % b; a = b; b = t; } return a; }

        // Feeds count samples (null: silence); returns how many output samples
        // are now in Output.
        public int Process(short[] input, int off, int count)
        {
            if (passThrough)
            {
                Ensure(ref Output, count);
                if (input != null) Array.Copy(input, off, Output, 0, count); else Array.Clear(Output, 0, count);
                InputCount += count; OutputCount += count;
                return count;
            }
            // append the input
            if (bufLen + count > buf.Length)
            {
                // drop what no further output needs
                long keepFrom = Math.Min(pos / OutRate - half + 1, bufStart + bufLen);
                int drop = (int)Math.Max(0, keepFrom - bufStart);
                Array.Copy(buf, drop, buf, 0, bufLen - drop);
                bufStart += drop; bufLen -= drop;
                if (bufLen + count > buf.Length) Array.Resize(ref buf, bufLen + count + OutRate);
            }
            if (input != null) for (int i = 0; i < count; i++) buf[bufLen + i] = input[off + i];
            else Array.Clear(buf, bufLen, count);
            bufLen += count;
            InputCount += count;

            int n = 0;
            long last = bufStart + bufLen - 1; // last input index available
            Ensure(ref Output, (int)((long)count * OutRate / InRate) + 2);
            while (true)
            {
                long i0 = pos / OutRate;
                if (i0 + half > last) break;
                long r = pos % OutRate;
                long ph = (r * phases + OutRate / 2) / OutRate;
                if (ph == phases) { ph = 0; i0++; if (i0 + half > last) break; }
                int b = (int)(i0 - half + 1 - bufStart), t0 = (int)ph * taps;
                double s = 0;
                for (int t = 0; t < taps; t++) s += buf[b + t] * table[t0 + t];
                if (n == Output.Length) Array.Resize(ref Output, 2 * n);
                Output[n++] = (short)Math.Max(-32768, Math.Min(32767, Math.Round(s)));
                pos += InRate;
            }
            OutputCount += n;
            return n;
        }

        static void Ensure(ref short[] a, int n) { if (a.Length < n) a = new short[n]; }
    }
}
