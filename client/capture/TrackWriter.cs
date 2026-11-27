// Writes one track (Spur) as a series of mono 16-bit WAV sections on the
// common QPC timeline. Timeline logic as in the spike prototype and
// spikes/audio-capture/common/trackwriter.py (commit 2189dbc): sample index = (ts - t0) * rate,
// exact re-sync on the first packet / after a delivery gap or a discontinuity,
// tolerance while flowing: 200 ms for endpoint devices (their QPC stamps can
// step by ~40 ms without any sample loss, measured with a C920), 5 ms for
// process loopback (its stamps show real 9-30 ms holes), never drop data,
// header patched every second.
//
// Sections: N (--section-seconds) is the target length. Each section is cut in
// a pause between N - M and N + M seconds after its start, M = min(10, N / 2):
// at the centre of the 300 ms window with the lowest RMS, each track on its
// own. All frames go to disk at once; when the section reaches N + M plus half
// a window, the quietest centre is picked, the frames after it are read back,
// cut off and become the start of the next section, so sections stay gapless
// and start_seconds is the sum of the frames before / rate. The file index is
// a running number per track (starting at first_index). The open file is
// "<track>-<index>.wav.part"; once complete it is renamed to
// "<track>-<index>.wav" and reported. A rate change (device switch) closes the
// current section early; the next one starts at the exact timeline position
// with the new rate.
//
// With --aec on (ADR 0006) the Eigene Spur's writer runs at 16 kHz and an
// EchoCanceller sits between the timeline and the section files: it holds
// placed frames back until the reference is there, so the files trail the
// timeline by Held frames. The Gegenueber-Spur's writer hands every placed
// frame (silence included) to a ReferenceTap. Without --aec nothing changes.
using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;

namespace VoxaCapture
{
    static class Clock
    {
        public static double Now() { return Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency; }
    }

    // A write to the section files failed (disk full, directory gone, rename
    // refused). The writer is broken from then on; the recording has to stop.
    class WriterException : Exception
    {
        public WriterException(Exception inner) : base(inner.Message, inner) { }
    }

    class TrackWriter
    {
        public readonly string Track;
        readonly string dir;
        readonly double t0, sectionSeconds; // sectionSeconds 0: one section for the whole run
        public int Rate { get; private set; }
        long tolFrames, preciseTolFrames;
        const double ResumeGap = 0.1;

        int index;            // index of the open section
        double rateStart;     // timeline seconds where the current rate began
        long sectionOffset;   // frames at the current rate before the open section
        double sectionStart;  // timeline seconds where the open section starts
        long sectionFrames;   // frames written into the open section
        long sectionLimit;    // the open section is cut at this many frames

        // Pause search of the open section, in frames from its start: candidate
        // cuts lie on a 10 ms grid ending at searchHi and not before searchLo;
        // blockSq holds the sum of squares per 10 ms block from searchFrom on.
        const int WindowBlocks = 30; // 300 ms
        const int HeaderBytes = 44;
        int block;
        long searchLo, searchHi, searchFrom;
        long[] blockSq;
        FileStream f;
        string partPath;
        double nextTs = double.NaN;
        double lastHeader;
        public double LastPacketWall = double.NaN;

        // --aec on: the echo cancellation (Eigene Spur) and the reference tap (Gegenueber-Spur)
        public EchoCanceller Aec { get; private set; }
        ReferenceTap reference;

        // stats for the "beendet" event
        public int Sections;
        public double Seconds, PaddedSeconds;

        // levels since the last TakeLevel()
        public bool Broken { get; private set; }

        readonly object levelLock = new object();
        double sumSq; long levelFrames; int peak;

        public TrackWriter(string track, string dir, int firstIndex, int rate, double t0, double sectionSeconds)
        {
            Track = track; this.dir = dir; this.t0 = t0; this.sectionSeconds = sectionSeconds;
            index = firstIndex;
            SetRate(rate);
            OpenSection(0);
        }

        // Timeline position (seconds since t0) of the next frame to be placed.
        public double Position { get { return sectionStart + (sectionFrames + Held) / (double)Rate; } }

        // Frames placed on the timeline but not yet in the section files.
        long Held { get { return Aec != null ? Aec.Pending : 0; } }

        // A write failure reaches the EchoCanceller as WriterException, so it is not taken for a DSP failure.
        public void AttachEchoCanceller(EchoCanceller aec)
        {
            Aec = aec;
            aec.Output = (data, count) =>
            {
                try { Write(data, count); }
                catch (Exception e) { throw e as WriterException ?? new WriterException(e); }
            };
        }

        public void AttachReference(ReferenceTap tap) { reference = tap; tap.Begin(Rate, Position); }

        void SetRate(int rate)
        {
            Rate = rate; tolFrames = (long)(0.2 * rate); preciseTolFrames = (long)(0.005 * rate);
        }

        string FinalPath(int i) { return Path.Combine(dir, string.Format(CultureInfo.InvariantCulture, "{0}-{1:D5}.wav", Track, i)); }

        // Opens a section that starts offset frames after rateStart, in a new
        // file or in file (already holding a header and nothing else counted yet).
        void OpenSection(long offset, FileStream file = null)
        {
            sectionOffset = offset;
            sectionStart = rateStart + offset / (double)Rate;
            sectionFrames = 0;
            sectionLimit = long.MaxValue;
            blockSq = null;
            if (sectionSeconds > 0)
            {
                // M = 10 s as decided for N >= 20; below, N / 2 keeps the earliest
                // cut positive (>= 0.5 s at the smallest N of 1 s) and the cut near N.
                double margin = Math.Min(10.0, sectionSeconds / 2);
                block = Math.Max(1, Rate / 100);
                long half = WindowBlocks / 2 * block;
                searchLo = (long)Math.Round((sectionSeconds - margin) * Rate);
                searchHi = (long)Math.Round((sectionSeconds + margin) * Rate);
                sectionLimit = searchHi + half;
                int blocks = (int)((sectionLimit - (searchLo - half) + block - 1) / block);
                searchFrom = sectionLimit - (long)blocks * block;
                blockSq = new long[blocks];
            }
            partPath = FinalPath(index) + ".part";
            if (file != null) f = file;
            else
            {
                f = new FileStream(partPath, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.Read, 1 << 16);
                WriteHeader();
            }
            lastHeader = Clock.Now();
        }

        // Closes the open section. Empty sections are deleted and keep their index.
        void FinishSection()
        {
            WriteHeader();
            f.Flush(true);
            f.Dispose();
            f = null;
            if (sectionFrames == 0) { File.Delete(partPath); return; }
            string final = FinalPath(index);
            File.Move(partPath, final);
            double duration = sectionFrames / (double)Rate;
            Seconds += duration; Sections++;
            var o = new JObj {
                { "event", "abschnitt" }, { "track", Track }, { "index", index }, { "file", final },
                { "start_seconds", sectionStart }, { "duration_seconds", duration },
                { "sample_rate", Rate }, { "frames", sectionFrames } };
            if (Aec != null) o.Add("aec", Aec.SectionMetric(sectionOffset, sectionOffset + sectionFrames));
            Events.Emit(o);
            index++;
        }

        void WriteHeader() { WriteHeader(f, sectionFrames); }

        void WriteHeader(FileStream f, long frames)
        {
            long pos = f.Position;
            f.Position = 0;
            var h = new BinaryWriter(f, Encoding.ASCII, true);
            uint data = (uint)(frames * 2);
            h.Write(Encoding.ASCII.GetBytes("RIFF")); h.Write(36 + data); h.Write(Encoding.ASCII.GetBytes("WAVE"));
            h.Write(Encoding.ASCII.GetBytes("fmt ")); h.Write(16); h.Write((short)1); h.Write((short)1);
            h.Write(Rate); h.Write(Rate * 2); h.Write((short)2); h.Write((short)16);
            h.Write(Encoding.ASCII.GetBytes("data")); h.Write(data);
            h.Flush();
            if (pos > 0) f.Position = pos;
            f.Flush(); // to the OS cache: survives a process kill
        }

        static readonly byte[] zeros = new byte[48000 * 2];

        // Places frames (or silence when data is null) on the timeline.
        void Append(short[] data, long count)
        {
            if (reference != null) reference.Put(data, count);
            if (Aec != null) Aec.Put(data, count); else Write(data, count);
        }

        // Writes frames (or silence when data is null), cutting at the section limit.
        void Write(short[] data, long count)
        {
            int off = 0;
            while (count > 0)
            {
                long room = sectionLimit - sectionFrames;
                int k = (int)Math.Min(Math.Min(count, room), zeros.Length / 2);
                if (data != null)
                {
                    var buf = new byte[k * 2];
                    Buffer.BlockCopy(data, off * 2, buf, 0, k * 2);
                    f.Write(buf, 0, buf.Length);
                    Measure(data, off, k);
                }
                else f.Write(zeros, 0, k * 2);
                sectionFrames += k; off += k; count -= k;
                if (sectionFrames >= sectionLimit) CutAtPause();
            }
        }

        // Adds the squares of data[off..off+k), written at sectionFrames, to blockSq.
        void Measure(short[] data, int off, int k)
        {
            if (blockSq == null) return;
            for (long p = Math.Max(sectionFrames, searchFrom); p < sectionFrames + k; p++)
            {
                long s = data[off + (int)(p - sectionFrames)];
                blockSq[(p - searchFrom) / block] += s * s;
            }
        }

        // Cuts the full section at the centre of its quietest 300 ms window (lowest
        // sum of squares). Candidates run from searchHi backwards and only a
        // strictly quieter one replaces the best: on equal RMS the latest wins, so
        // silence or a steady tone is cut at searchHi (N + M). The frames after
        // the cut are read back from the file and open the next section.
        void CutAtPause()
        {
            int blocks = blockSq.Length;
            long sum = 0;
            for (int i = blocks - WindowBlocks; i < blocks; i++) sum += blockSq[i];
            long best = sum, cut = searchHi;
            for (int j = 1; blocks - j - WindowBlocks >= 0 && searchHi - j * (long)block >= searchLo; j++)
            {
                sum += blockSq[blocks - j - WindowBlocks] - blockSq[blocks - j];
                if (sum < best) { best = sum; cut = searchHi - j * (long)block; }
            }

            int tailFrames = (int)(sectionFrames - cut);
            var bytes = new byte[tailFrames * 2];
            f.Position = HeaderBytes + cut * 2;
            for (int read = 0; read < bytes.Length; )
            {
                int n = f.Read(bytes, read, bytes.Length - read);
                if (n <= 0) throw new IOException("section file is shorter than written");
                read += n;
            }
            // The tail goes to the next .part file before the old one is cut
            // short: a kill or write failure in between leaves the tail in both
            // files (overlap, nothing lost) instead of in memory only.
            string nextPart = FinalPath(index + 1) + ".part";
            FileStream next = null;
            try
            {
                next = new FileStream(nextPart, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.Read, 1 << 16);
                WriteHeader(next, tailFrames);
                next.Position = HeaderBytes;
                next.Write(bytes, 0, bytes.Length);
                next.Flush(); // to the OS cache: survives a process kill
            }
            catch (Exception)
            {
                // the old .part still holds everything
                if (next != null) { next.Dispose(); try { File.Delete(nextPart); } catch (Exception) { } }
                throw;
            }
            try
            {
                f.SetLength(HeaderBytes + cut * 2);
                sectionFrames = cut;
                FinishSection();
            }
            catch (Exception) { next.Dispose(); throw; } // the tail stays in the next .part
            OpenSection(sectionOffset + cut, next);
            var tail = new short[tailFrames];
            Buffer.BlockCopy(bytes, 0, tail, 0, bytes.Length);
            Measure(tail, 0, tailFrames);
            sectionFrames = tailFrames; // at most 2 M + half a window < N + M: never reaches the next cut
        }

        void Pad(long n)
        {
            if (n <= 0) return;
            Append(null, n);
            PaddedSeconds += n / (double)Rate;
        }

        public void WritePacket(double ts, short[] mono, int count, double arrival, bool tight, bool discontinuity)
        {
            if (Broken) return;
            try { WritePacketCore(ts, mono, count, arrival, tight, discontinuity); }
            catch (Exception e) { throw Fail(e); }
        }

        // Marks the writer broken; the open .part file is left as it is.
        WriterException Fail(Exception e)
        {
            Broken = true;
            if (reference != null) reference.Close();
            if (f != null) { try { f.Dispose(); } catch (Exception) { } f = null; }
            return e as WriterException ?? new WriterException(e);
        }

        void WritePacketCore(double ts, short[] mono, int count, double arrival, bool tight, bool discontinuity)
        {
            long target = (long)Math.Round((ts - t0 - sectionStart) * Rate);
            long behind = target - sectionFrames - Held;
            bool resumed = double.IsNaN(nextTs) || ts - nextTs > ResumeGap || discontinuity;
            if (behind > (resumed ? 0 : tight ? preciseTolFrames : tolFrames)) Pad(behind);
            Append(mono, count);
            nextTs = ts + count / (double)Rate;
            LastPacketWall = arrival;
            lock (levelLock)
            {
                for (int i = 0; i < count; i++)
                {
                    int s = mono[i];
                    sumSq += (double)s * s;
                    int a = s < 0 ? -s : s;
                    if (a > peak) peak = a;
                }
                levelFrames += count;
            }
            MaybeHeader();
        }

        // Watchdog / stop: fill silence up to QPC time t.
        public void PadUntil(double t)
        {
            if (Broken) return;
            try { PadUntilCore(t); }
            catch (Exception e) { throw Fail(e); }
        }

        void PadUntilCore(double t)
        {
            long target = (long)Math.Round((t - t0 - sectionStart) * Rate);
            long placed = sectionFrames + Held;
            if (target > placed) Pad(target - placed);
            MaybeHeader();
        }

        // Next packet is placed exactly at its timestamp (used after a device switch).
        public void ResetSync() { nextTs = double.NaN; }

        // Device switch to a different rate: silence up to QPC time t, close the
        // section there and continue with a new section at the new rate.
        public void ChangeRate(int rate, double t)
        {
            if (Broken) return;
            try
            {
                PadUntilCore(t);
                double start = Position;
                FinishSection();
                SetRate(rate);
                rateStart = start;
                if (reference != null) reference.Begin(rate, start);
                OpenSection(0);
                ResetSync();
            }
            catch (Exception e) { throw Fail(e); }
        }

        // RMS and peak (0..1) of the captured audio since the last call.
        public double[] TakeLevel()
        {
            lock (levelLock)
            {
                double rms = levelFrames > 0 ? Math.Sqrt(sumSq / levelFrames) / 32768.0 : 0.0;
                double pk = peak / 32768.0;
                sumSq = 0; levelFrames = 0; peak = 0;
                return new[] { rms, pk };
            }
        }

        void MaybeHeader()
        {
            double now = Clock.Now();
            if (now - lastHeader >= 1.0) { WriteHeader(); lastHeader = now; }
        }

        public void Close()
        {
            if (reference != null) reference.Close();
            if (Broken || f == null) return;
            try
            {
                if (Aec != null) Aec.Drain();
                FinishSection();
            }
            catch (Exception e) { throw Fail(e); }
        }
    }
}
