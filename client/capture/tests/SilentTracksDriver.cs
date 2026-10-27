// Test driver, built only by test_capture_helper.py (csc /main:...) together
// with the helper sources. Runs Program.RunRecording with two tracks that have
// no capture client, so only the watchdog writes silence: the section and stop
// logic runs for real while no audio device is opened. With "aec" the Eigene
// Spur runs through the echo cancellation (real DSP) as with --aec on.
//
//   SilentTracksDriver.exe OUTDIR SECTION_SECONDS [aec]
using System;
using System.Globalization;
using System.Reflection;

namespace VoxaCapture.Tests
{
    static class SilentTracksDriver
    {
        static int Main(string[] args)
        {
            string dir = args[0];
            double sectionSeconds = double.Parse(args[1], CultureInfo.InvariantCulture);
            Program.T0 = Clock.Now();
            var tracks = new[] { Silent("eigene", 16000), Silent("gegenueber", 48000) };
            EchoCanceller aec = null;
            if (args.Length > 2 && args[2] == "aec")
            {
                Exception error;
                aec = Program.StartAec(out error);
                if (error != null) Program.ReportAecError(error);
            }
            Program.CreateWriters(tracks, dir, 0, sectionSeconds, aec);
            Events.Emit(new JObj { { "event", "gestartet" }, { "tracks", Program.DescribeTracks(tracks) } });
            return Program.RunRecording(tracks);
        }

        static Track Silent(string name, int rate)
        {
            var ctor = typeof(Track).GetConstructor(BindingFlags.NonPublic | BindingFlags.Instance, null,
                new[] { typeof(string), typeof(int), typeof(int) }, null);
            var t = (Track)ctor.Invoke(new object[] { name, Wasapi.eCapture, 0 });
            t.Rate = rate;
            return t;
        }
    }
}
