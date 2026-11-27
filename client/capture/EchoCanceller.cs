// Echo cancellation of the Eigene Spur (ADR 0006). With --aec on:
//
//   Gegenueber-Spur: frames placed on the timeline (silence in pauses included)
//     -> ReferenceTap: resampled to 16 kHz -> ReferenceBuffer (timeline index)
//   Eigene Spur: packets -> Resampler 16 kHz (Track) -> timeline (TrackWriter)
//     -> EchoCanceller -> section files at 16 kHz
//
// Both tracks share the timeline, so the reference of microphone sample n is
// reference sample n; the EchoCanceller holds the microphone back until the
// Gegenueber-Spur has reached it (at most 1 s, then silence counts as
// reference), delays the reference per the DelayTracker and runs the DSP in
// 10 ms frames. The DSP output is one frame late; it is written at the
// position of its input, so the Eigene Spur does not move. On a jump of the
// delay and on every device switch the DSP starts afresh (the device switch
// also discards the delay estimates); the samples the old DSP still owes are
// written unprocessed. If the DSP fails, the microphone is written unprocessed
// for the rest of the recording (one non-fatal "fehler", code "aec").
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Threading;

namespace VoxaCapture
{
    // The reference at 16 kHz by timeline index, written by the Gegenueber-Spur's
    // thread, read by the Eigene Spur's thread. Outside the kept range it reads as silence.
    class ReferenceBuffer
    {
        const int Size = 16 * EchoCanceller.Rate; // 16 s
        readonly short[] ring = new short[Size];
        readonly object gate = new object();
        long end;      // samples [0, end) are written
        bool closed;   // the Gegenueber-Spur has ended: nothing more will come

        public void Write(long index, short[] data, int count)
        {
            lock (gate)
            {
                for (; end < index; end++) ring[end % Size] = 0; // a hole (e.g. after a rate change): silence
                for (int i = (int)Math.Max(0, end - index); i < count; i++) ring[(index + i) % Size] = data[i];
                end = Math.Max(end, index + count);
                Monitor.PulseAll(gate);
            }
        }

        public void Read(long from, short[] dest, int count)
        {
            lock (gate)
                for (int i = 0; i < count; i++)
                {
                    long j = from + i;
                    dest[i] = j >= 0 && j < end && j >= end - Size ? ring[j % Size] : (short)0;
                }
        }

        // True once samples up to index (exclusive) are there or nothing more will come.
        public bool Has(long index) { lock (gate) return end >= index || closed; }

        public bool WaitFor(long index, int timeoutMs)
        {
            int until = Environment.TickCount + timeoutMs;
            lock (gate)
            {
                while (end < index && !closed)
                {
                    int left = until - Environment.TickCount;
                    if (left <= 0 || !Monitor.Wait(gate, left)) return false;
                }
                return true;
            }
        }

        public void Close() { lock (gate) { closed = true; Monitor.PulseAll(gate); } }
    }

    // Takes the frames the Gegenueber-Spur places on the timeline (TrackWriter)
    // and writes them at 16 kHz into the ReferenceBuffer.
    class ReferenceTap
    {
        readonly ReferenceBuffer buffer;
        Resampler rs;
        long next; // timeline index (16 kHz) of the next output sample

        public ReferenceTap(ReferenceBuffer buffer) { this.buffer = buffer; }

        // The placed frames now run at rate from timeline second start on.
        public void Begin(int rate, double start)
        {
            if (rate == Resampler.OutRate) { next = (long)Math.Round(start * rate); rs = new Resampler(rate); return; }
            next = (long)Math.Ceiling(start * Resampler.OutRate - 1e-6);
            rs = new Resampler(rate, (next / (double)Resampler.OutRate - start) * rate);
        }

        // Frames (null: silence) placed after the previous ones.
        public void Put(short[] data, long count)
        {
            for (long off = 0; off < count; )
            {
                int k = (int)Math.Min(count - off, Resampler.OutRate);
                short[] part = data;
                if (data != null && off > 0) { part = new short[k]; Array.Copy(data, off, part, 0, k); }
                int n = rs.Process(part, 0, k);
                buffer.Write(next, rs.Output, n);
                next += n;
                off += k;
            }
        }

        public void Close() { buffer.Close(); }
    }

    class EchoCanceller
    {
        public const int Rate = VoiceCaptureDsp.Rate;
        const int Frame = VoiceCaptureDsp.Frame, Latency = VoiceCaptureDsp.Latency;
        const int Window = Rate / 2;        // Kennzahl: 0.5 s windows
        const int MaxPending = Rate;        // wait at most 1 s for the reference, then go on with silence
        const int Chunk = Rate / 4;
        const int MicRing = 4 * Rate, RefRing = Rate;
        const double ActiveSq = 184.27 * 184.27; // reference RMS -45 dBFS, squared

        // Creates the DSP; test drivers replace it (missing DSP, failing DSP).
        public static Func<VoiceCaptureDsp> CreateDsp = () => new VoiceCaptureDsp();

        public readonly ReferenceBuffer Reference = new ReferenceBuffer();
        public Action<short[], long> Output; // the section files (TrackWriter)

        readonly DelayTracker tracker = new DelayTracker();
        readonly short[] mic = new short[MicRing];          // raw microphone by timeline index
        readonly short[] refDelayed = new short[RefRing];   // reference as fed to the DSP, by timeline index
        readonly object gate = new object();
        VoiceCaptureDsp dsp;
        long placed, processed, written; // microphone received / fed to the DSP / handed to Output
        long dspStart, dspOut;           // first index fed to the current DSP, outputs received from it
        long restartAt = -1;             // timeline index of a requested restart (device switch)
        long failedAt = -1;
        long limit = long.MaxValue;      // Drain: nothing at or after this index is written
        int restarts;

        // Kennzahl: per window (end index, dB) with the AEC running and the reference active
        readonly List<long> windowEnd = new List<long>();
        readonly List<double> windowDb = new List<double>();
        double winMic, winOut, winRef;
        bool winRaw;

        readonly short[] gccMic = new short[DelayTracker.Win], gccRef = new short[DelayTracker.Win + DelayTracker.MaxLag];
        readonly short[] micFrame = new short[Frame], refFrame = new short[Frame];
        readonly short[] refWin = new short[Frame + Rate + 2 * FractionalDelay.Half + 4];
        readonly double[] shift = new double[Frame];
        readonly short[] outBuf = new short[Rate / 10];
        int outCount;

        EchoCanceller() { }

        // Creates the echo cancellation; throws when the DSP is missing or refuses its setup.
        public static EchoCanceller Start()
        {
            var c = new EchoCanceller();
            c.dsp = CreateDsp();
            return c;
        }

        // Frames placed on the timeline but not yet handed to Output.
        public long Pending { get { return placed - written; } }

        // Microphone frames at 16 kHz (null: silence), following the previous ones on the timeline.
        public void Put(short[] data, long count)
        {
            for (long off = 0; off < count; )
            {
                int k = (int)Math.Min(count - off, Chunk);
                for (int i = 0; i < k; i++) mic[(placed + i) % MicRing] = data != null ? data[off + i] : (short)0;
                placed += k; off += k;
                Process(false);
            }
        }

        // Called from any track thread after geraet_gewechselt (seconds on the timeline).
        public void RequestRestart(double seconds)
        {
            lock (gate) restartAt = Math.Max(restartAt, (long)Math.Round(Math.Max(0, seconds) * Rate));
        }

        // At the end: waits briefly for the reference, processes and hands out
        // everything. Silence after the end pushes the DSP's last frames out (it
        // returns a frame's output only after the next one); nothing after the
        // end is written.
        public void Drain()
        {
            long end = placed;
            Reference.WaitFor(end + Frame + FractionalDelay.Half + 1, 2000);
            limit = end;
            Process(true);
            for (int i = 0; i < 4 && failedAt < 0 && written < end; i++)
            {
                Put(null, Frame - placed % Frame);
                Process(true);
            }
            EmitRaw(end); // only if the DSP still owes samples
            Flush();
            if (dsp != null) { dsp.Dispose(); dsp = null; }
        }

        void Process(bool draining)
        {
            while (placed - processed >= Frame)
            {
                long p = processed;
                if (!draining && placed - p < MaxPending && !Reference.Has(p + Frame + FractionalDelay.Half + 1)) break;
                Step(p);
            }
            Flush();
        }

        void Step(long p)
        {
            bool restart;
            lock (gate)
            {
                restart = restartAt >= 0 && p >= restartAt;
                if (restart) restartAt = -1;
            }
            if (failedAt < 0)
            {
                try
                {
                    if (restart) { tracker.Reset(p); Restart(p); }
                    if (tracker.Due(p))
                    {
                        for (int i = 0; i < gccMic.Length; i++) gccMic[i] = mic[(p - DelayTracker.Win + i) % MicRing];
                        Reference.Read(p - DelayTracker.Win - DelayTracker.MaxLag, gccRef, gccRef.Length);
                        if (tracker.Update(p, gccMic, gccRef)) Restart(p);
                    }
                    double maxShift = 0, minShift = double.MaxValue;
                    for (int i = 0; i < Frame; i++)
                    {
                        micFrame[i] = mic[(p + i) % MicRing];
                        shift[i] = tracker.ShiftSamples(p + i);
                        maxShift = Math.Max(maxShift, shift[i]);
                        minShift = Math.Min(minShift, shift[i]);
                    }
                    long from = p - (long)Math.Ceiling(maxShift) - FractionalDelay.Half - 1;
                    int len = (int)(p + Frame - (long)Math.Floor(minShift) + FractionalDelay.Half + 1 - from);
                    Reference.Read(from, refWin, len);
                    FractionalDelay.Apply(refWin, from, p, shift, Frame, refFrame);
                    for (int i = 0; i < Frame; i++) refDelayed[(p + i) % RefRing] = refFrame[i];
                    int n = dsp.Process(micFrame, refFrame);
                    for (int j = 0; j < n; j++)
                    {
                        long idx = dspOut++;
                        if (idx < Latency) continue;
                        if (dspStart + idx - Latency != written) throw new InvalidOperationException("DSP output out of step");
                        Emit(dsp.Output[j], true);
                    }
                }
                catch (WriterException) { throw; } // the section files, not the DSP
                catch (Exception e) { Fail(p, e); }
            }
            processed = p + Frame;
            if (failedAt >= 0) EmitRaw(processed);
        }

        // A new DSP from timeline index p on; the old one's last samples are written unprocessed.
        void Restart(long p)
        {
            EmitRaw(p);
            if (dsp != null) { dsp.Dispose(); dsp = null; }
            restarts++;
            dsp = CreateDsp();
            dspStart = p; dspOut = 0;
        }

        void Fail(long p, Exception e)
        {
            failedAt = p;
            if (dsp != null) { try { dsp.Dispose(); } catch (Exception) { } dsp = null; }
            var ce = e as COMException;
            Events.Error("aec", "eigene: echo cancellation failed: " + e.Message + "; the track continues without it",
                false, "eigene", ce != null ? ce.ErrorCode : 0);
        }

        void EmitRaw(long upTo) { while (written < upTo) Emit(mic[written % MicRing], false); }

        void Emit(short v, bool cancelled)
        {
            if (written >= limit) { written++; return; } // after the end (Drain)
            double m = mic[written % MicRing], r = cancelled ? refDelayed[written % RefRing] : 0;
            winMic += m * m; winOut += (double)v * v; winRef += r * r;
            if (!cancelled) winRaw = true;
            outBuf[outCount++] = v;
            written++;
            if (written % Window == 0)
            {
                if (!winRaw && winRef >= ActiveSq * Window)
                {
                    windowEnd.Add(written);
                    windowDb.Add(10 * Math.Log10(Math.Max(winMic, 1) / Math.Max(winOut, 1)));
                }
                winMic = winOut = winRef = 0; winRaw = false;
            }
            if (outCount == outBuf.Length) Flush();
        }

        void Flush()
        {
            if (outCount == 0) return;
            int n = outCount;
            outCount = 0; // Output may cut a section and ask for SectionMetric
            Output(outBuf, n);
        }

        // "aec" block of an abschnitt covering timeline indices [from, to).
        public JObj SectionMetric(long from, long to)
        {
            var db = new List<double>();
            for (int i = 0; i < windowEnd.Count; i++) if (windowEnd[i] > from && windowEnd[i] <= to) db.Add(windowDb[i]);
            double bypassed = failedAt < 0 ? 0 : Math.Max(0, to - Math.Max(from, failedAt)) / (double)Rate;
            return new JObj { { "erle_db", Median(db) }, { "windows", db.Count }, { "bypassed_seconds", bypassed } };
        }

        // "aec" block of "beendet" for the whole recording.
        public JObj Summary()
        {
            double delay = tracker.DelayMs(processed);
            return new JObj {
                { "erle_db", Median(new List<double>(windowDb)) }, { "windows", windowDb.Count },
                { "delay_ms", double.IsNaN(delay) ? (object)null : Math.Round(delay, 1) },
                { "drift_ms_per_min", double.IsNaN(tracker.A) ? (object)null : Math.Round(tracker.B * 60, 2) },
                { "delay_jumps", tracker.Jumps }, { "restarts", restarts },
                { "failed_at_seconds", failedAt < 0 ? (object)null : failedAt / (double)Rate } };
        }

        static object Median(List<double> v)
        {
            if (v.Count == 0) return null;
            v.Sort();
            return Math.Round(v[v.Count / 2], 1);
        }
    }
}
