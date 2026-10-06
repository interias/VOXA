// Writes one track (Spur) as a series of mono 16-bit WAV sections on the
// common QPC timeline. Timeline logic as in the spike prototype and
// spikes/audio-capture/common/trackwriter.py (commit 2189dbc): sample index = (ts - t0) * rate,
// exact re-sync on the first packet / after a delivery gap or a discontinuity,
// tolerance while flowing: 200 ms for endpoint devices (their QPC stamps can
// step by ~40 ms without any sample loss, measured with a C920), 5 ms for
// process loopback (its stamps show real 9-30 ms holes), never drop data,
// header patched every second.
//
// Sections: sections follow the grid [k * N, (k + 1) * N) seconds of the
// timeline, sample-exact at the track's rate. The file index is a running
// number per track (starting at first_index), so it equals k only without a
// rate change. The open file is "<track>-<index>.wav.part";
// once full it is renamed to "<track>-<index>.wav" and reported. A rate change
// (device switch) closes the current section early; the next one starts at the
// exact timeline position with the new rate and ends on the regular grid.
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
        double sectionStart;  // timeline seconds where the open section starts
        long sectionFrames;   // frames written into the open section
        long sectionLimit;    // the open section is complete at this many frames
        FileStream f;
        string partPath;
        double nextTs = double.NaN;
        double lastHeader;
        public double LastPacketWall = double.NaN;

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
            OpenSection(0.0);
        }

        // Timeline position (seconds since t0) of the next frame to be written.
        public double Position { get { return sectionStart + sectionFrames / (double)Rate; } }

        void SetRate(int rate)
        {
            Rate = rate; tolFrames = (long)(0.2 * rate); preciseTolFrames = (long)(0.005 * rate);
        }

        string FinalPath(int i) { return Path.Combine(dir, string.Format(CultureInfo.InvariantCulture, "{0}-{1:D5}.wav", Track, i)); }

        void OpenSection(double start)
        {
            sectionStart = start;
            sectionFrames = 0;
            sectionLimit = long.MaxValue;
            if (sectionSeconds > 0)
            {
                double boundary = (Math.Floor(start / sectionSeconds + 1e-9) + 1) * sectionSeconds;
                sectionLimit = (long)Math.Round((boundary - start) * Rate);
                if (sectionLimit <= 0) sectionLimit = (long)Math.Round((boundary + sectionSeconds - start) * Rate);
            }
            partPath = FinalPath(index) + ".part";
            f = new FileStream(partPath, FileMode.CreateNew, FileAccess.Write, FileShare.Read, 1 << 16);
            WriteHeader();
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
            Events.Emit(new JObj {
                { "event", "abschnitt" }, { "track", Track }, { "index", index }, { "file", final },
                { "start_seconds", sectionStart }, { "duration_seconds", duration },
                { "sample_rate", Rate }, { "frames", sectionFrames } });
            index++;
        }

        void WriteHeader()
        {
            long pos = f.Position;
            f.Position = 0;
            var h = new BinaryWriter(f, Encoding.ASCII, true);
            uint data = (uint)(sectionFrames * 2);
            h.Write(Encoding.ASCII.GetBytes("RIFF")); h.Write(36 + data); h.Write(Encoding.ASCII.GetBytes("WAVE"));
            h.Write(Encoding.ASCII.GetBytes("fmt ")); h.Write(16); h.Write((short)1); h.Write((short)1);
            h.Write(Rate); h.Write(Rate * 2); h.Write((short)2); h.Write((short)16);
            h.Write(Encoding.ASCII.GetBytes("data")); h.Write(data);
            h.Flush();
            if (pos > 0) f.Position = pos;
            f.Flush(); // to the OS cache: survives a process kill
        }

        static readonly byte[] zeros = new byte[48000 * 2];

        // Appends frames (or silence when data is null), splitting at section boundaries.
        void Append(short[] data, long count)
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
                }
                else f.Write(zeros, 0, k * 2);
                sectionFrames += k; off += k; count -= k;
                if (sectionFrames >= sectionLimit)
                {
                    double next = sectionStart + sectionLimit / (double)Rate;
                    FinishSection();
                    OpenSection(Math.Round(next / sectionSeconds) * sectionSeconds); // exact grid value
                }
            }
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
            if (f != null) { try { f.Dispose(); } catch (Exception) { } f = null; }
            return e as WriterException ?? new WriterException(e);
        }

        void WritePacketCore(double ts, short[] mono, int count, double arrival, bool tight, bool discontinuity)
        {
            long target = (long)Math.Round((ts - t0 - sectionStart) * Rate);
            long behind = target - sectionFrames;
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
            if (target > sectionFrames) Pad(target - sectionFrames);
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
                OpenSection(start);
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
            if (Broken || f == null) return;
            try { FinishSection(); }
            catch (Exception e) { throw Fail(e); }
        }
    }
}
