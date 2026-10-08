// Test driver, built only by test_capture_helper.py (csc /main:...) together
// with the helper sources. Runs Program.RunRecording with two tracks that have
// no capture client, so only the watchdog writes silence: the section and stop
// logic runs for real while no audio device is opened.
//
//   SilentTracksDriver.exe OUTDIR SECTION_SECONDS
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
            var tracks = new[] { Silent("eigene", 16000, dir, sectionSeconds), Silent("gegenueber", 48000, dir, sectionSeconds) };
            return Program.RunRecording(tracks);
        }

        static Track Silent(string name, int rate, string dir, double sectionSeconds)
        {
            var ctor = typeof(Track).GetConstructor(BindingFlags.NonPublic | BindingFlags.Instance, null,
                new[] { typeof(string), typeof(int), typeof(int) }, null);
            var t = (Track)ctor.Invoke(new object[] { name, Wasapi.eCapture, 0 });
            t.Rate = rate;
            t.Writer = new TrackWriter(name, dir, 0, rate, Program.T0, sectionSeconds);
            return t;
        }
    }
}
