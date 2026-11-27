// Candidate B: the SpeexDSP acoustic echo canceller (MDF, libspeexdsp/mdf.c,
// floating-point build with TWO_PATH) ported to C# 5, one microphone and one
// reference channel, plus an optional residual echo suppressor reduced from
// libspeexdsp/preprocess.c (echo part only, no noise suppression, no AGC).
//
// Ported from SpeexDSP (mdf.c, preprocess.c; https://gitlab.xiph.org/xiph/speexdsp).
// Changes against the original: C# instead of C, float build only, C = K = 1,
// own radix-2 real FFT with the smallft packing and scaling of fftwrap.c
// (forward scaled by 1/N, inverse unscaled), no playback/capture buffering
// (the caller passes time-aligned frames), and in the suppressor a Wiener gain
// with speech-presence weighting instead of the MMSE-LSA gain, linear bins
// instead of the Bark filter bank, residual echo as the only noise term.
//
// mdf.c:        Copyright (C) 2003-2008 Jean-Marc Valin
// preprocess.c: Copyright (C) 2003 Epic Games (written by Jean-Marc Valin),
//               Copyright (C) 2004-2006 Epic Games
//
// Redistribution and use in source and binary forms, with or without
// modification, are permitted provided that the following conditions are
// met:
//
// 1. Redistributions of source code must retain the above copyright notice,
// this list of conditions and the following disclaimer.
//
// 2. Redistributions in binary form must reproduce the above copyright
// notice, this list of conditions and the following disclaimer in the
// documentation and/or other materials provided with the distribution.
//
// 3. The name of the author may not be used to endorse or promote products
// derived from this software without specific prior written permission.
//
// THIS SOFTWARE IS PROVIDED BY THE AUTHOR ``AS IS'' AND ANY EXPRESS OR
// IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
// WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
// DISCLAIMED. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY DIRECT,
// INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
// (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
// SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
// HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT,
// STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN
// ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
// POSSIBILITY OF SUCH DAMAGE.
using System;

namespace AecSpike
{
    class SpeexMdf : IAec
    {
        readonly int frameSize, tailMs;
        readonly bool res;
        public string Name { get; private set; }

        public SpeexMdf(int frameSize, int tailMs, bool residualSuppression)
        {
            this.frameSize = frameSize; this.tailMs = tailMs; res = residualSuppression;
            Name = "Speex MDF (Frame " + frameSize + ", Filter " + tailMs + " ms" + (res ? ", RES" : "") + ")";
        }

        public short[] Process(short[] mic, short[] reference)
        {
            var st = new SpeexEchoState(frameSize, tailMs * Signals.Rate / 1000);
            st.SetSamplingRate(Signals.Rate);
            var pre = res ? new SpeexEchoSuppressor(st) : null;
            var y = new short[mic.Length];
            var inF = new short[frameSize]; var farF = new short[frameSize]; var outF = new short[frameSize];
            for (int k = 0; k + frameSize <= mic.Length; k += frameSize)
            {
                Array.Copy(mic, k, inF, 0, frameSize);
                Array.Copy(reference, k, farF, 0, frameSize);
                st.Cancel(inF, farF, outF);
                if (pre != null) pre.Run(outF);
                Array.Copy(outF, 0, y, k, frameSize);
            }
            return y;
        }
    }

    // Real FFT of size N in the packing of smallft: [r0, r1, i1, ..., r(N/2-1), i(N/2-1), r(N/2)].
    class RealFft
    {
        readonly int n;
        readonly double[] re, im, cosT, sinT;
        readonly int[] rev;

        public RealFft(int n)
        {
            this.n = n;
            re = new double[n]; im = new double[n];
            cosT = new double[n / 2]; sinT = new double[n / 2];
            for (int i = 0; i < n / 2; i++) { cosT[i] = Math.Cos(2 * Math.PI * i / n); sinT[i] = Math.Sin(2 * Math.PI * i / n); }
            rev = new int[n];
            int bits = 0; while ((1 << bits) < n) bits++;
            for (int i = 0; i < n; i++) { int r = 0; for (int b = 0; b < bits; b++) if ((i & (1 << b)) != 0) r |= 1 << (bits - 1 - b); rev[i] = r; }
        }

        void Complex(bool inverse)
        {
            for (int i = 0; i < n; i++) { int j = rev[i]; if (i < j) { double t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; } }
            for (int len = 2; len <= n; len <<= 1)
            {
                int step = n / len, half = len / 2;
                for (int i = 0; i < n; i += len)
                    for (int j = 0; j < half; j++)
                    {
                        double wr = cosT[j * step], wi = inverse ? sinT[j * step] : -sinT[j * step];
                        int a = i + j, b = a + half;
                        double tr = re[b] * wr - im[b] * wi, ti = re[b] * wi + im[b] * wr;
                        re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
                    }
            }
        }

        // spx_fft: forward, scaled by 1/N.
        public void Forward(float[] input, int inOff, float[] output, int outOff)
        {
            for (int i = 0; i < n; i++) { re[i] = input[inOff + i]; im[i] = 0; }
            Complex(false);
            double s = 1.0 / n;
            output[outOff] = (float)(re[0] * s);
            for (int k = 1; k < n / 2; k++) { output[outOff + 2 * k - 1] = (float)(re[k] * s); output[outOff + 2 * k] = (float)(im[k] * s); }
            output[outOff + n - 1] = (float)(re[n / 2] * s);
        }

        // spx_ifft: inverse, unscaled.
        public void Backward(float[] input, int inOff, float[] output, int outOff)
        {
            re[0] = input[inOff]; im[0] = 0;
            re[n / 2] = input[inOff + n - 1]; im[n / 2] = 0;
            for (int k = 1; k < n / 2; k++)
            {
                re[k] = input[inOff + 2 * k - 1]; im[k] = input[inOff + 2 * k];
                re[n - k] = re[k]; im[n - k] = -im[k];
            }
            Complex(true);
            for (int i = 0; i < n; i++) output[outOff + i] = (float)re[i];
        }
    }

    // speex_echo_state (mdf.c), float build, TWO_PATH, one mic, one speaker.
    class SpeexEchoState
    {
        const float MIN_LEAK = .005f, VAR1_SMOOTH = .36f, VAR2_SMOOTH = .7225f, VAR1_UPDATE = .5f, VAR2_UPDATE = .25f, VAR_BACKTRACK = 4f;

        public readonly int FrameSize, N, M;
        int cancelCount, adapted, saturated, screwedUp, samplingRate = 8000;
        float specAverage, beta0, betaMax, sumAdapt;
        public float LeakEstimate;
        float[] e, x, X, input, y, lastY, Y, E, PHI, W, foreground, power, power1, wtmp, Rf, Yf, Xf, Eh, Yh, prop;
        public readonly float[] Window;
        float Davg1, Davg2, Dvar1, Dvar2, Pey, Pyy;
        float memX, memD, memE, preemph, notchRadius;
        readonly float[] notchMem = new float[2];
        public readonly RealFft Fft;
        public int Resets;

        public SpeexEchoState(int frameSize, int filterLength)
        {
            FrameSize = frameSize;
            N = 2 * frameSize;
            M = (filterLength + frameSize - 1) / frameSize;
            Fft = new RealFft(N);
            Window = new float[N];
            for (int i = 0; i < N; i++) Window[i] = (float)(.5 - .5 * Math.Cos(2 * Math.PI * i / N));
            Init();
        }

        void Init()
        {
            cancelCount = 0; sumAdapt = 0; saturated = 0; screwedUp = 0;
            e = new float[N]; x = new float[N]; input = new float[FrameSize]; y = new float[N]; lastY = new float[N];
            Rf = new float[FrameSize + 1]; Yf = new float[FrameSize + 1]; Xf = new float[FrameSize + 1];
            Yh = new float[FrameSize + 1]; Eh = new float[FrameSize + 1];
            X = new float[(M + 1) * N]; Y = new float[N]; E = new float[N];
            W = new float[M * N]; foreground = new float[M * N]; PHI = new float[N];
            power = new float[FrameSize + 1]; power1 = new float[FrameSize + 1];
            wtmp = new float[N]; prop = new float[M];
            for (int i = 0; i <= FrameSize; i++) power1[i] = 1f;
            float decay = (float)Math.Exp(-2.4 / M), sum;
            prop[0] = .7f; sum = prop[0];
            for (int i = 1; i < M; i++) { prop[i] = prop[i - 1] * decay; sum += prop[i]; }
            for (int i = M - 1; i >= 0; i--) prop[i] = (.8f * prop[i]) / sum;
            memX = memD = memE = 0;
            preemph = .9f;
            notchMem[0] = notchMem[1] = 0;
            adapted = 0;
            Pey = Pyy = 1f;
            Davg1 = Davg2 = 0; Dvar1 = Dvar2 = 0;
            LeakEstimate = 0;
            SetSamplingRate(samplingRate);
        }

        // SPEEX_ECHO_SET_SAMPLING_RATE
        public void SetSamplingRate(int rate)
        {
            samplingRate = rate;
            specAverage = (float)FrameSize / rate;
            beta0 = (2.0f * FrameSize) / rate;
            betaMax = (.5f * FrameSize) / rate;
            notchRadius = rate < 12000 ? .9f : rate < 24000 ? .982f : .992f;
        }

        void FilterDcNotch16(short[] inp, float radius, float[] output, int len, float[] mem)
        {
            float den2 = radius * radius + .7f * (1 - radius) * (1 - radius);
            for (int i = 0; i < len; i++)
            {
                float vin = inp[i];
                float vout = mem[0] + vin;
                mem[0] = mem[1] + 2 * (-vin + radius * vout);
                mem[1] = vin - den2 * vout;
                output[i] = radius * vout;
            }
        }

        static float InnerProd(float[] a, int aOff, float[] b, int bOff, int len)
        {
            float sum = 0;
            for (int i = 0; i < len; i++) sum += a[aOff + i] * b[bOff + i];
            return sum;
        }

        static void PowerSpectrumAccum(float[] X, int off, float[] ps, int N)
        {
            ps[0] += X[off] * X[off];
            int i, j;
            for (i = 1, j = 1; i < N - 1; i += 2, j++) ps[j] += X[off + i] * X[off + i] + X[off + i + 1] * X[off + i + 1];
            ps[j] += X[off + i] * X[off + i];
        }

        public static void PowerSpectrum(float[] X, float[] ps, int N)
        {
            ps[0] = X[0] * X[0];
            int i, j;
            for (i = 1, j = 1; i < N - 1; i += 2, j++) ps[j] = X[i] * X[i] + X[i + 1] * X[i + 1];
            ps[j] = X[i] * X[i];
        }

        // acc = sum over blocks of X_j * W_j (complex, packed)
        static void SpectralMulAccum(float[] X, float[] W, float[] acc, int N, int M)
        {
            Array.Clear(acc, 0, N);
            for (int j = 0; j < M; j++)
            {
                int xo = j * N, wo = j * N, i;
                acc[0] += X[xo] * W[wo];
                for (i = 1; i < N - 1; i += 2)
                {
                    acc[i] += X[xo + i] * W[wo + i] - X[xo + i + 1] * W[wo + i + 1];
                    acc[i + 1] += X[xo + i + 1] * W[wo + i] + X[xo + i] * W[wo + i + 1];
                }
                acc[i] += X[xo + i] * W[wo + i];
            }
        }

        // prod = p * w * conj(X) * Y
        static void WeightedSpectralMulConj(float[] w, float p, float[] X, int xo, float[] Y, float[] prod, int N)
        {
            int i, j;
            float Wt = p * w[0];
            prod[0] = Wt * X[xo] * Y[0];
            for (i = 1, j = 1; i < N - 1; i += 2, j++)
            {
                Wt = p * w[j];
                prod[i] = Wt * (X[xo + i] * Y[i] + X[xo + i + 1] * Y[i + 1]);
                prod[i + 1] = Wt * (-X[xo + i + 1] * Y[i] + X[xo + i] * Y[i + 1]);
            }
            Wt = p * w[j];
            prod[i] = Wt * X[xo + i] * Y[i];
        }

        void AdjustProp()
        {
            float maxSum = 1, propSum = 1;
            for (int i = 0; i < M; i++)
            {
                float tmp = 1;
                for (int j = 0; j < N; j++) tmp += W[i * N + j] * W[i * N + j];
                prop[i] = (float)Math.Sqrt(tmp);
                if (prop[i] > maxSum) maxSum = prop[i];
            }
            for (int i = 0; i < M; i++) { prop[i] += .1f * maxSum; propSum += prop[i]; }
            for (int i = 0; i < M; i++) prop[i] = .99f * prop[i] / propSum;
        }

        // speex_echo_cancellation(st, in, far_end, out)
        public void Cancel(short[] inp, short[] farEnd, short[] output)
        {
            int F = FrameSize;
            float Syy, See, Sxx, Sdd, Sff, Dbf, Sey;
            bool updateForeground;
            float pey = 1f, pyy = 1f, alpha, alpha1, RER, tmp32;

            cancelCount++;
            float ss = .35f / M, ss1 = 1 - ss;

            // DC notch, then pre-emphasis of the microphone
            FilterDcNotch16(inp, notchRadius, input, F, notchMem);
            for (int i = 0; i < F; i++)
            {
                float t = input[i] - preemph * memD;
                memD = input[i];
                input[i] = t;
            }
            // far end into x with pre-emphasis
            for (int i = 0; i < F; i++)
            {
                x[i] = x[i + F];
                x[i + F] = farEnd[i] - preemph * memX;
                memX = farEnd[i];
            }
            // shift X and transform x
            Array.Copy(X, 0, X, N, M * N);
            Fft.Forward(x, 0, X, 0);

            Sxx = 0;
            // foreground filter
            SpectralMulAccum(X, foreground, Y, N, M);
            Fft.Backward(Y, 0, e, 0);
            for (int i = 0; i < F; i++) e[i] = input[i] - e[i + F];
            Sff = InnerProd(e, 0, e, 0, F);

            if (adapted != 0) AdjustProp();
            // weight gradient
            if (saturated == 0)
            {
                for (int j = M - 1; j >= 0; j--)
                {
                    WeightedSpectralMulConj(power1, prop[j], X, (j + 1) * N, E, PHI, N);
                    for (int i = 0; i < N; i++) W[j * N + i] += PHI[i];
                }
            }
            else saturated--;

            // AUMDF: constrain one block per frame (plus block 0)
            for (int j = 0; j < M; j++)
            {
                if (j == 0 || cancelCount % (M - 1) == j - 1)
                {
                    Fft.Backward(W, j * N, wtmp, 0);
                    for (int i = F; i < N; i++) wtmp[i] = 0;
                    Fft.Forward(wtmp, 0, W, j * N);
                }
            }

            Array.Clear(Rf, 0, F + 1); Array.Clear(Yf, 0, F + 1); Array.Clear(Xf, 0, F + 1);

            // background filter, difference in response
            SpectralMulAccum(X, W, Y, N, M);
            Fft.Backward(Y, 0, y, 0);
            for (int i = 0; i < F; i++) e[i] = e[i + F] - y[i + F];
            Dbf = 10 + InnerProd(e, 0, e, 0, F);
            for (int i = 0; i < F; i++) e[i] = input[i] - y[i + F];
            See = InnerProd(e, 0, e, 0, F);

            // foreground update logic
            Davg1 = .6f * Davg1 + .4f * (Sff - See);
            Davg2 = .85f * Davg2 + .15f * (Sff - See);
            Dvar1 = VAR1_SMOOTH * Dvar1 + (.4f * Sff) * (.4f * Dbf);
            Dvar2 = VAR2_SMOOTH * Dvar2 + (.15f * Sff) * (.15f * Dbf);

            updateForeground = false;
            if ((Sff - See) * Math.Abs(Sff - See) > Sff * Dbf) updateForeground = true;
            else if (Davg1 * Math.Abs(Davg1) > VAR1_UPDATE * Dvar1) updateForeground = true;
            else if (Davg2 * Math.Abs(Davg2) > VAR2_UPDATE * Dvar2) updateForeground = true;

            if (updateForeground)
            {
                Davg1 = Davg2 = 0; Dvar1 = Dvar2 = 0;
                Array.Copy(W, foreground, M * N);
                for (int i = 0; i < F; i++) e[i + F] = Window[i + F] * e[i + F] + Window[i] * y[i + F];
            }
            else
            {
                bool resetBackground = false;
                if (-(Sff - See) * Math.Abs(Sff - See) > VAR_BACKTRACK * (Sff * Dbf)) resetBackground = true;
                if (-Davg1 * Math.Abs(Davg1) > VAR_BACKTRACK * Dvar1) resetBackground = true;
                if (-Davg2 * Math.Abs(Davg2) > VAR_BACKTRACK * Dvar2) resetBackground = true;
                if (resetBackground)
                {
                    Array.Copy(foreground, W, M * N);
                    for (int i = 0; i < F; i++) y[i + F] = e[i + F];
                    for (int i = 0; i < F; i++) e[i] = input[i] - y[i + F];
                    See = Sff;
                    Davg1 = Davg2 = 0; Dvar1 = Dvar2 = 0;
                }
            }

            Sey = Syy = Sdd = 0;
            // output with de-emphasis (foreground echo estimate in e[F..])
            for (int i = 0; i < F; i++)
            {
                float tmpOut = input[i] - e[i + F];
                tmpOut = tmpOut + preemph * memE;
                if (inp[i] <= -32000 || inp[i] >= 32000) { if (saturated == 0) saturated = 1; }
                output[i] = (short)Math.Max(-32768, Math.Min(32767, Math.Floor(.5 + tmpOut)));
                memE = tmpOut;
            }
            // error for the filter update
            for (int i = 0; i < F; i++) { e[i + F] = e[i]; e[i] = 0; }
            Sey += InnerProd(e, F, y, F, F);
            Syy += InnerProd(y, F, y, F, F);
            Sdd += InnerProd(input, 0, input, 0, F);
            Fft.Forward(e, 0, E, 0);
            for (int i = 0; i < F; i++) y[i] = 0;
            Fft.Forward(y, 0, Y, 0);
            PowerSpectrumAccum(E, 0, Rf, N);
            PowerSpectrumAccum(Y, 0, Yf, N);

            // sanity check
            if (!(Syy >= 0 && Sxx >= 0 && See >= 0) || !(Sff < N * 1e9 && Syy < N * 1e9 && Sxx < N * 1e9))
            {
                screwedUp += 50;
                for (int i = 0; i < F; i++) output[i] = 0;
            }
            else if (Sff > Sdd + N * 10000) screwedUp++;
            else screwedUp = 0;
            if (screwedUp >= 50)
            {
                Resets++;
                Init(); // speex_echo_state_reset
                return;
            }

            See = Math.Max(See, N * 100);
            Sxx += InnerProd(x, F, x, F, F);
            PowerSpectrumAccum(X, 0, Xf, N);

            // smoothed far-end power
            for (int j = 0; j <= F; j++) power[j] = ss1 * power[j] + 1 + ss * Xf[j];

            // filtered spectra and correlations
            for (int j = F; j >= 0; j--)
            {
                float eh = Rf[j] - Eh[j], yh = Yf[j] - Yh[j];
                pey += eh * yh;
                pyy += yh * yh;
                Eh[j] = (1 - specAverage) * Eh[j] + specAverage * Rf[j];
                Yh[j] = (1 - specAverage) * Yh[j] + specAverage * Yf[j];
            }
            pyy = (float)Math.Sqrt(pyy);
            pey = pey / pyy;

            tmp32 = beta0 * Syy;
            if (tmp32 > betaMax * See) tmp32 = betaMax * See;
            alpha = tmp32 / See;
            alpha1 = 1f - alpha;
            Pey = alpha1 * Pey + alpha * pey;
            Pyy = alpha1 * Pyy + alpha * pyy;
            if (Pyy < 1f) Pyy = 1f;
            if (Pey < MIN_LEAK * Pyy) Pey = MIN_LEAK * Pyy;
            if (Pey > Pyy) Pey = Pyy;
            LeakEstimate = Pey / Pyy;

            // residual to error ratio
            RER = (.0001f * Sxx + 3f * LeakEstimate * Syy) / See;
            if (RER < Sey * Sey / (1 + See * Syy)) RER = Sey * Sey / (1 + See * Syy);
            if (RER > .5f) RER = .5f;

            if (adapted == 0 && sumAdapt > M && LeakEstimate * Syy > .03f * Syy) adapted = 1;

            if (adapted != 0)
            {
                for (int i = 0; i <= F; i++)
                {
                    float r = LeakEstimate * Yf[i], ee = Rf[i] + 1;
                    if (r > .5f * ee) r = .5f * ee;
                    r = .7f * r + .3f * (RER * ee);
                    power1[i] = r / (ee * (power[i] + 10));
                }
            }
            else
            {
                float adaptRate = 0;
                if (Sxx > N * 1000)
                {
                    tmp32 = .25f * Sxx;
                    if (tmp32 > See) tmp32 = See;
                    adaptRate = tmp32 / See;
                }
                for (int i = 0; i <= F; i++) power1[i] = adaptRate / (power[i] + 10);
                sumAdapt += adaptRate;
            }

            for (int i = 0; i < F; i++) lastY[i] = lastY[F + i];
            if (adapted != 0)
                for (int i = 0; i < F; i++) lastY[F + i] = inp[i] - output[i];
            else
                for (int i = 0; i < F; i++) lastY[F + i] = x[F + i]; // not adapted: far end directly
        }

        // speex_echo_get_residual: power spectrum of the residual echo (FrameSize + 1 bins).
        public void GetResidual(float[] residual)
        {
            for (int i = 0; i < N; i++) y[i] = Window[i] * lastY[i];
            Fft.Forward(y, 0, Y, 0);
            PowerSpectrum(Y, residual, N);
            float leak2 = LeakEstimate > .5f ? 1f : 2 * LeakEstimate;
            for (int i = 0; i <= FrameSize; i++) residual[i] = leak2 * residual[i];
        }
    }

    // Residual echo suppression reduced from speex_preprocess_run (preprocess.c):
    // echo_noise = max(.6 echo_noise, residual), decision-directed a-priori SNR,
    // speech presence probability, gain floor from echo_suppress (-40 dB) and
    // echo_suppress_active (-15 dB) weighted by the frame speech probability.
    // 50 % overlap with a sqrt-Hann window, so the output lags one frame.
    class SpeexEchoSuppressor
    {
        const float EchoSuppress = -40, EchoSuppressActive = -15;
        readonly SpeexEchoState st;
        readonly int F, N;
        readonly float[] win, frame, spec, ps, residual, echoNoise, oldPs, prior, post, zeta, gain, inbuf, outbuf, tmp;

        public SpeexEchoSuppressor(SpeexEchoState st)
        {
            this.st = st; F = st.FrameSize; N = st.N;
            win = new float[N];
            for (int i = 0; i < N; i++) win[i] = (float)Math.Sin(Math.PI * (i + .5) / N);
            frame = new float[N]; spec = new float[N]; tmp = new float[N];
            ps = new float[F + 1]; residual = new float[F + 1]; echoNoise = new float[F + 1]; oldPs = new float[F + 1];
            prior = new float[F + 1]; post = new float[F + 1]; zeta = new float[F + 1]; gain = new float[F + 1];
            inbuf = new float[F]; outbuf = new float[F];
            for (int i = 0; i <= F; i++) { gain[i] = 1; prior[i] = 1; }
        }

        static float Qcurve(float x) { return 1f / (1f + .15f / Math.Max(x, 1e-6f)); }

        public void Run(short[] io)
        {
            for (int i = 0; i < F; i++) { frame[i] = inbuf[i] * win[i]; frame[F + i] = io[i] * win[F + i]; inbuf[i] = io[i]; }
            st.Fft.Forward(frame, 0, spec, 0);
            SpeexEchoState.PowerSpectrum(spec, ps, N);

            st.GetResidual(residual);
            float zframe = 0;
            for (int i = 0; i <= F; i++)
            {
                echoNoise[i] = Math.Max(.6f * echoNoise[i], residual[i]);
                float totNoise = 1 + echoNoise[i];
                post[i] = Math.Min(ps[i] / totNoise - 1, 100f);
                float g = .1f + .89f * Sq(oldPs[i] / (oldPs[i] + totNoise));
                prior[i] = Math.Min(g * Math.Max(0, post[i]) + (1 - g) * oldPs[i] / totNoise, 100f);
                zeta[i] = .7f * zeta[i] + .3f * prior[i];
                zframe += zeta[i];
            }
            float pframe = .1f + .9f * Qcurve(zframe / (F + 1));
            float echoFloor = (float)Math.Exp(.2302585f * (EchoSuppress * (1 - pframe) + EchoSuppressActive * pframe));

            for (int i = 0; i <= F; i++)
            {
                float priorRatio = prior[i] / (prior[i] + 1);
                float theta = priorRatio * (1 + post[i]);
                float p1 = .199f + .8f * Qcurve(zeta[i]);
                float q = Math.Min(1 - pframe * p1, .9999f);
                float p = 1f / (1f + (q / (1f - q)) * (1 + prior[i]) * (float)Math.Exp(-Math.Min(theta, 20f)));
                float g = priorRatio; // Wiener gain (instead of MMSE-LSA)
                float floor = (float)Math.Sqrt(echoFloor * echoNoise[i] / (1 + echoNoise[i]));
                gain[i] = g;
                oldPs[i] = .2f * oldPs[i] + .8f * g * g * ps[i];
                float t = p * (float)Math.Sqrt(g) + (1 - p) * (float)Math.Sqrt(floor);
                float g2 = Math.Min(1f, t * t);
                if (i == 0) spec[0] *= g2;
                else if (i == F) spec[N - 1] *= g2;
                else { spec[2 * i - 1] *= g2; spec[2 * i] *= g2; }
            }

            st.Fft.Backward(spec, 0, tmp, 0);
            for (int i = 0; i < F; i++)
            {
                float v = outbuf[i] + tmp[i] * win[i];
                io[i] = (short)Math.Max(-32768, Math.Min(32767, Math.Floor(.5 + v)));
                outbuf[i] = tmp[F + i] * win[F + i];
            }
        }

        static float Sq(float v) { return v * v; }
    }
}
