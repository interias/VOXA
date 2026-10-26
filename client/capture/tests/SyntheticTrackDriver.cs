// Test driver, built only by test_capture_helper.py (csc /main:...) together
// with the helper sources. Feeds a TrackWriter with a synthetic signal in
// 10 ms packets on an exact timeline, without any device: a 400 Hz triangle
// tone (integer samples, whole periods per 10 ms block), optionally with
// silence from PAUSE_START for PAUSE_SECONDS. Prints the abschnitt events.
//
//   SyntheticTrackDriver.exe OUTDIR RATE SECTION_SECONDS TOTAL_SECONDS [PAUSE_START PAUSE_SECONDS]
using System;
using System.Globalization;

namespace VoxaCapture.Tests
{
    static class SyntheticTrackDriver
    {
        static int Main(string[] args)
        {
            var inv = CultureInfo.InvariantCulture;
            string dir = args[0];
            int rate = int.Parse(args[1], inv);
            double sectionSeconds = double.Parse(args[2], inv);
            long total = (long)Math.Round(double.Parse(args[3], inv) * rate);
            long pauseFrom = long.MaxValue, pauseTo = long.MaxValue;
            if (args.Length > 4)
            {
                pauseFrom = (long)Math.Round(double.Parse(args[4], inv) * rate);
                pauseTo = pauseFrom + (long)Math.Round(double.Parse(args[5], inv) * rate);
            }

            var writer = new TrackWriter("eigene", dir, 0, rate, 0.0, sectionSeconds);
            int period = rate / 400, packet = rate / 100;
            var mono = new short[packet];
            try
            {
                for (long pos = 0; pos < total; pos += packet)
                {
                    int count = (int)Math.Min(packet, total - pos);
                    for (int i = 0; i < count; i++) mono[i] = Sample(pos + i, period, pauseFrom, pauseTo);
                    writer.WritePacket(pos / (double)rate, mono, count, Clock.Now(), true, false);
                }
                writer.Close();
            }
            catch (WriterException e)
            {
                Console.Error.WriteLine("SyntheticTrackDriver: " + e.Message);
                return 4; // as the helper on an output failure
            }
            return 0;
        }

        // Must match synthetic_sample() in test_capture_helper.py.
        static short Sample(long i, int period, long pauseFrom, long pauseTo)
        {
            if (i >= pauseFrom && i < pauseTo) return 0;
            long phase = i % period;
            return (short)((Math.Abs(2 * phase - period) - period / 2) * (16000 / period));
        }
    }
}
