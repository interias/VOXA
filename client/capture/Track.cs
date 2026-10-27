// One track (Spur): a capture client plus its TrackWriter, polled on its own
// thread. Endpoint tracks (microphone, playback device) switch to the
// Windows-Standard when their device disappears (IMMNotificationClient or
// AUDCLNT_E_DEVICE_INVALIDATED) or, if they follow the Windows-Standard, when
// the default changes. The gap is filled with silence via the common clock.
using System;
using System.Runtime.InteropServices;
using System.Threading;

namespace VoxaCapture
{
    class Track
    {
        const int AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
        const int AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000;
        const int AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = unchecked((int)0x80000000);

        public readonly string Name;     // "eigene" or "gegenueber"
        public readonly int Flow;        // eCapture (mic) or eRender (playback device)
        public readonly int Pid;         // > 0: process loopback on this process tree
        public volatile bool FollowsDefault;
        public volatile string DeviceId;
        public string DeviceName;
        public int Rate, Channels, Bits;
        bool isFloat;
        IAudioClient client;
        IAudioCaptureClient cap;
        AutoResetEvent evt;

        public TrackWriter Writer;
        public Thread Thread;
        public volatile bool Stop;
        public double StopAt = double.PositiveInfinity;
        public int Switches;

        // --aec on (ADR 0006): the Eigene Spur goes to 16 kHz before the timeline,
        // and a device switch of either track restarts the echo cancellation.
        public Resampler MicResampler;
        public EchoCanceller Aec;

        string pendingReason;            // set by the notification thread
        double switchBegin = double.NaN; // QPC time the current switch started
        bool failed;                     // non-recoverable error: silence until stop
        bool noDeviceReported;
        bool outputFailed;

        Track(string name, int flow, int pid) { Name = name; Flow = flow; Pid = pid; }

        public bool IsApp { get { return Pid > 0; } }

        // ------------------------------------------------------------ open
        public static Track Endpoint(string name, int flow, IMMDevice dev, bool followsDefault)
        {
            var t = new Track(name, flow, 0) { FollowsDefault = followsDefault };
            t.OpenEndpoint(dev);
            return t;
        }

        void OpenEndpoint(IMMDevice dev)
        {
            string id = Wasapi.Id(dev);
            string name = Wasapi.FriendlyName(dev);
            object o;
            Wasapi.Check(dev.Activate(ref Wasapi.IID_IAudioClient, Wasapi.CLSCTX_ALL, IntPtr.Zero, out o), "Activate");
            var c = (IAudioClient)o;
            IntPtr fmt = IntPtr.Zero;
            try
            {
                Wasapi.Check(c.GetMixFormat(out fmt), "GetMixFormat");
                ParseFormat(fmt);
                // polling (no event) works for capture and loopback alike
                Wasapi.Check(c.Initialize(0, Flow == Wasapi.eRender ? AUDCLNT_STREAMFLAGS_LOOPBACK : 0, 2000000, 0, fmt, IntPtr.Zero), "Initialize");
            }
            catch (Exception) { Marshal.ReleaseComObject(c); throw; }
            finally { if (fmt != IntPtr.Zero) Marshal.FreeCoTaskMem(fmt); }
            client = c;
            FinishInit();
            DeviceId = id; DeviceName = name;
        }

        // Process loopback: only the audio of process tree `pid` (Windows 10 2004+).
        public static Track App(string name, int pid, string processName)
        {
            var t = new Track(name, Wasapi.eRender, pid) { DeviceName = processName };
            // AUDIOCLIENT_ACTIVATION_PARAMS { type=1 (PROCESS_LOOPBACK), pid, mode=0 (include tree) }
            IntPtr p = Marshal.AllocHGlobal(12);
            Marshal.WriteInt32(p, 0, 1); Marshal.WriteInt32(p, 4, pid); Marshal.WriteInt32(p, 8, 0);
            // PROPVARIANT { vt=VT_BLOB(65), blob { cbSize=12, pBlobData=p } }
            IntPtr pv = Marshal.AllocHGlobal(24);
            for (int i = 0; i < 24; i++) Marshal.WriteByte(pv, i, 0);
            Marshal.WriteInt16(pv, 0, 65); Marshal.WriteInt32(pv, 8, 12); Marshal.WriteIntPtr(pv, 16, p);
            IntPtr fmt = IntPtr.Zero;
            try
            {
                var h = new ActivationHandler();
                IActivateAudioInterfaceAsyncOperation op;
                Wasapi.Check(Native.ActivateAudioInterfaceAsync("VAD\\Process_Loopback", ref Wasapi.IID_IAudioClient, pv, h, out op), "ActivateAudioInterfaceAsync");
                if (!h.Done.WaitOne(5000)) throw new TimeoutException("app audio activation timed out");
                Wasapi.Check(h.Result, "app audio activation");
                t.client = (IAudioClient)h.Client;
                // no mix format for this virtual device: ask for 48 kHz stereo 16-bit
                t.Rate = 48000; t.Channels = 2; t.Bits = 16; t.isFloat = false;
                fmt = Marshal.AllocHGlobal(18);
                Marshal.WriteInt16(fmt, 0, 1); Marshal.WriteInt16(fmt, 2, 2); Marshal.WriteInt32(fmt, 4, 48000);
                Marshal.WriteInt32(fmt, 8, 48000 * 4); Marshal.WriteInt16(fmt, 12, 4); Marshal.WriteInt16(fmt, 14, 16); Marshal.WriteInt16(fmt, 16, 0);
                t.evt = new AutoResetEvent(false);
                Wasapi.Check(t.client.Initialize(0, AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
                    2000000, 0, fmt, IntPtr.Zero), "Initialize(app audio)");
                Wasapi.Check(t.client.SetEventHandle(t.evt.SafeWaitHandle.DangerousGetHandle()), "SetEventHandle");
                t.FinishInit();
            }
            finally
            {
                if (fmt != IntPtr.Zero) Marshal.FreeHGlobal(fmt);
                Marshal.FreeHGlobal(pv); Marshal.FreeHGlobal(p);
            }
            return t;
        }

        void ParseFormat(IntPtr fmt)
        {
            int tag = (ushort)Marshal.ReadInt16(fmt, 0);
            Channels = Marshal.ReadInt16(fmt, 2);
            Rate = Marshal.ReadInt32(fmt, 4);
            Bits = Marshal.ReadInt16(fmt, 14);
            if (tag == 0xFFFE) tag = (ushort)Marshal.ReadInt16(fmt, 24); // SubFormat.Data1
            isFloat = tag == 3;
            if (!(isFloat && Bits == 32) && Bits != 16 && Bits != 32)
                throw new NotSupportedException("unsupported mix format: " + Bits + " bit");
        }

        void FinishInit()
        {
            object o;
            Wasapi.Check(client.GetService(ref Wasapi.IID_IAudioCaptureClient, out o), "GetService");
            cap = (IAudioCaptureClient)o;
        }

        void Release()
        {
            if (client != null) { try { client.Stop(); } catch (Exception) { } }
            if (cap != null) { try { Marshal.ReleaseComObject(cap); } catch (Exception) { } }
            if (client != null) { try { Marshal.ReleaseComObject(client); } catch (Exception) { } }
            cap = null; client = null;
        }

        // ---------------------------------------------------- notifications
        // Called from the notification thread; the capture thread does the work.
        public void RequestSwitch(string reason)
        {
            if (IsApp) return;
            Interlocked.CompareExchange(ref pendingReason, reason, null);
        }

        // ------------------------------------------------------------- run
        // Nothing may escape this thread: an unhandled exception would kill the
        // process without "beendet".
        public void Run()
        {
            try
            {
                try { if (client != null) Wasapi.Check(client.Start(), "Start"); }
                catch (Exception e) { HandleError(e); }
                while (!Stop)
                {
                    try { Step(); }
                    catch (Exception e) { HandleError(e); }
                }
                Release();
                try { Writer.PadUntil(StopAt); Writer.Close(); }
                catch (Exception e) { HandleError(e); }
            }
            catch (Exception e)
            {
                try
                {
                    Events.Error("intern", Name + ": " + e.Message, true, Name, 0);
                    Program.Abort(Program.ExitInternal);
                }
                catch (Exception) { }
            }
        }

        void Step()
        {
            if (Writer.Broken) { Thread.Sleep(20); return; } // waiting for the stop

            string reason = Interlocked.Exchange(ref pendingReason, null);
            if (reason != null) Switch(reason);

            if (client == null)
            {
                Thread.Sleep(20);
                Watchdog();
                if (!failed && !double.IsNaN(switchBegin) && Clock.Now() - lastRetry >= 1.0) { lastRetry = Clock.Now(); Switch(retryReason); }
                return;
            }

            if (evt != null) evt.WaitOne(20); else Thread.Sleep(10);
            uint next;
            Wasapi.Check(cap.GetNextPacketSize(out next), "GetNextPacketSize");
            while (next > 0)
            {
                IntPtr data; uint frames, flags; ulong devPos, qpc;
                Wasapi.Check(cap.GetBuffer(out data, out frames, out flags, out devPos, out qpc), "GetBuffer");
                double arrival = Clock.Now();
                bool precise = (flags & 4) == 0 && qpc != 0;
                double ts = precise ? qpc * 1e-7 : arrival - frames / (double)Rate;
                bool disc = (flags & 1) != 0 && !double.IsNaN(Writer.LastPacketWall);
                short[] mono = (flags & 2) != 0 ? new short[frames] : ToMono(data, (int)frames);
                Wasapi.Check(cap.ReleaseBuffer(frames), "ReleaseBuffer");
                if (ts < StopAt) Deliver(ts, mono, (int)frames, arrival, precise && IsApp, disc && precise);
                Wasapi.Check(cap.GetNextPacketSize(out next), "GetNextPacketSize");
            }
            Watchdog();
        }

        // Hands a packet to the writer. With MicResampler the frames it returns
        // start a few samples before the packet (the kernel holds them back); the
        // timestamp is moved by exactly that, so the timeline stays exact.
        public void Deliver(double ts, short[] mono, int frames, double arrival, bool tight, bool discontinuity)
        {
            if (MicResampler == null) { Writer.WritePacket(ts, mono, frames, arrival, tight, discontinuity); return; }
            double lead = MicResampler.OutputCount / (double)Resampler.OutRate - MicResampler.InputCount / (double)MicResampler.InRate;
            int n = MicResampler.Process(mono, 0, frames);
            Writer.WritePacket(ts + lead, MicResampler.Output, n, arrival, tight, discontinuity);
        }

        double lastRetry;
        string retryReason;

        void Watchdog()
        {
            double now = Clock.Now();
            double last = double.IsNaN(Writer.LastPacketWall) ? 0 : Writer.LastPacketWall;
            if (now - last > 0.3) Writer.PadUntil(Math.Min(now - 0.2, StopAt));
        }

        void HandleError(Exception e)
        {
            var ce = e as COMException;
            if (!IsApp && ce != null && ce.ErrorCode == Wasapi.AUDCLNT_E_DEVICE_INVALIDATED && !Writer.Broken)
            {
                try { Switch("geraet_ungueltig"); return; }
                catch (Exception e2) { e = e2; ce = e2 as COMException; }
            }
            if (e is WriterException)
            {
                // output failure, not a device failure: report once and stop the whole recording
                Release();
                if (outputFailed) return;
                outputFailed = true;
                Events.Error("ausgabe", Name + ": writing the section file failed: " + e.Message + "; recording stops", true, Name, 0);
                Program.Abort(Program.ExitIo);
                return;
            }
            Release();
            failed = true;
            Events.Error("spur", Name + ": " + e.Message + "; track continues with silence", false, Name, ce != null ? ce.ErrorCode : 0);
        }

        // Re-open the track on the Windows-Standard. If there is none (yet), the
        // track stays silent and the switch is retried every second.
        void Switch(string reason)
        {
            if (double.IsNaN(switchBegin))
            {
                // default changed to the device we already use: nothing to do
                if (reason == "standard_geaendert" && client != null)
                {
                    IMMDevice cur = Wasapi.DefaultDevice(Flow);
                    if (cur != null && Wasapi.Id(cur) == DeviceId) return;
                }
                switchBegin = Clock.Now();
                retryReason = reason;
                lastRetry = switchBegin;
                Release();
                oldId = DeviceId; oldName = DeviceName;
            }
            if (failed) return;
            IMMDevice dev = Wasapi.DefaultDevice(Flow);
            if (dev == null)
            {
                if (!noDeviceReported)
                    Events.Error("geraet", Name + ": no Windows default device available; track continues with silence", false, Name, 0);
                noDeviceReported = true;
                return;
            }
            int oldRate = Writer.Rate;
            try { OpenEndpoint(dev); Wasapi.Check(client.Start(), "Start"); }
            catch (Exception e)
            {
                Release();
                if (!noDeviceReported)
                    Events.Error("geraet", Name + ": opening the Windows default device failed: " + e.Message + "; retrying", false, Name,
                        e is COMException ? ((COMException)e).ErrorCode : 0);
                noDeviceReported = true;
                return;
            }
            double now = Clock.Now();
            bool newSection = ApplyDeviceChange(oldRate, now);
            FollowsDefault = true;
            Switches++;
            Events.Emit(new JObj {
                { "event", "geraet_gewechselt" }, { "track", Name }, { "reason", retryReason },
                { "old_id", oldId }, { "old_name", oldName }, { "new_id", DeviceId }, { "new_name", DeviceName },
                { "at_seconds", switchBegin - Program.T0 }, { "gap_seconds", now - switchBegin },
                { "sample_rate", Rate }, { "new_section", newSection } });
            switchBegin = double.NaN;
            noDeviceReported = false;
        }

        string oldId, oldName;

        // The new device runs (Rate set): a new rate closes the section, except
        // with MicResampler (the Eigene Spur stays at 16 kHz, a new resampler
        // takes the new rate); the next packet is placed at its timestamp; the
        // echo cancellation starts afresh. Returns whether a new section began.
        public bool ApplyDeviceChange(int oldRate, double now)
        {
            bool newSection = MicResampler == null && Rate != oldRate;
            if (MicResampler != null) MicResampler = new Resampler(Rate);
            if (newSection) Writer.ChangeRate(Rate, Math.Min(now, StopAt));
            Writer.ResetSync();
            if (Aec != null) Aec.RequestRestart(Math.Min(now, StopAt) - Program.T0);
            return newSection;
        }

        short[] ToMono(IntPtr data, int frames)
        {
            var mono = new short[frames];
            int ch = Channels;
            if (isFloat && Bits == 32)
            {
                var tmp = new float[frames * ch];
                Marshal.Copy(data, tmp, 0, tmp.Length);
                for (int i = 0; i < frames; i++)
                {
                    float s = 0; for (int c = 0; c < ch; c++) s += tmp[i * ch + c];
                    s = s / ch * 32767f; mono[i] = (short)Math.Max(-32768f, Math.Min(32767f, s));
                }
            }
            else if (Bits == 16)
            {
                var tmp = new short[frames * ch];
                Marshal.Copy(data, tmp, 0, tmp.Length);
                for (int i = 0; i < frames; i++) { int s = 0; for (int c = 0; c < ch; c++) s += tmp[i * ch + c]; mono[i] = (short)(s / ch); }
            }
            else // 32-bit int PCM
            {
                var tmp = new int[frames * ch];
                Marshal.Copy(data, tmp, 0, tmp.Length);
                for (int i = 0; i < frames; i++) { long s = 0; for (int c = 0; c < ch; c++) s += tmp[i * ch + c]; mono[i] = (short)((s / ch) >> 16); }
            }
            return mono;
        }

        public JObj Describe()
        {
            var o = new JObj { { "source", IsApp ? "app" : "device" } };
            if (IsApp) { o.Add("pid", Pid); o.Add("process_name", DeviceName); }
            else { o.Add("device_id", DeviceId); o.Add("name", DeviceName); o.Add("follows_default", FollowsDefault); }
            o.Add("sample_rate", Rate); o.Add("channels", Channels);
            return o;
        }
    }

    // Routes device notifications to the tracks (called on a system thread).
    class DeviceWatcher : IMMNotificationClient
    {
        readonly Track[] tracks;
        public DeviceWatcher(Track[] tracks) { this.tracks = tracks; }

        public int OnDeviceStateChanged(string id, int newState)
        {
            if (newState != Wasapi.DEVICE_STATE_ACTIVE)
                foreach (var t in tracks) if (!t.IsApp && t.DeviceId == id) t.RequestSwitch("geraet_entfernt");
            return 0;
        }

        public int OnDeviceAdded(string id) { return 0; }
        public int OnDeviceRemoved(string id)
        {
            foreach (var t in tracks) if (!t.IsApp && t.DeviceId == id) t.RequestSwitch("geraet_entfernt");
            return 0;
        }

        public int OnDefaultDeviceChanged(int flow, int role, string defaultDeviceId)
        {
            if (role != Wasapi.eConsole || defaultDeviceId == null) return 0;
            foreach (var t in tracks)
                if (!t.IsApp && t.Flow == flow && t.FollowsDefault && t.DeviceId != defaultDeviceId)
                    t.RequestSwitch("standard_geaendert");
            return 0;
        }

        public int OnPropertyValueChanged(string id, PropertyKey key) { return 0; }
    }
}
