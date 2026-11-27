// The Windows Voice Capture DSP (CLSID_CWMAudioAEC) as a DirectX Media Object
// in filter mode (ADR 0006; prototype docs/spikes/0002-echounterdrueckung/WindowsDsp.cs):
// the helper hands in microphone (input stream 0) and reference (input stream 1)
// itself, 10 ms of 16 kHz mono 16-bit PCM each, and pulls the echo-cancelled
// microphone from output stream 0, one frame (10 ms) late. No audio device is
// opened. Both inputs carry the same nominal timestamps (frame index * 10 ms),
// never the QPC stamps of the packets. The property IDs were checked against
// the documented defaults in the spike (AecBench.exe --probe), as there is no
// wmcodecdsp.h on the machine.
using System;
using System.Runtime.InteropServices;

namespace VoxaCapture
{
    [ComImport, Guid("d8ad0f58-5494-4102-97c5-ec798e59bcf4"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMediaObject
    {
        [PreserveSig] int GetStreamCount(out uint inputs, out uint outputs);
        [PreserveSig] int GetInputStreamInfo(uint stream, out uint flags);
        [PreserveSig] int GetOutputStreamInfo(uint stream, out uint flags);
        [PreserveSig] int GetInputType(uint stream, uint typeIndex, IntPtr mt);
        [PreserveSig] int GetOutputType(uint stream, uint typeIndex, IntPtr mt);
        [PreserveSig] int SetInputType(uint stream, IntPtr mt, uint flags);
        [PreserveSig] int SetOutputType(uint stream, IntPtr mt, uint flags);
        [PreserveSig] int GetInputCurrentType(uint stream, IntPtr mt);
        [PreserveSig] int GetOutputCurrentType(uint stream, IntPtr mt);
        [PreserveSig] int GetInputSizeInfo(uint stream, out uint size, out uint maxLookahead, out uint alignment);
        [PreserveSig] int GetOutputSizeInfo(uint stream, out uint size, out uint alignment);
        [PreserveSig] int GetInputMaxLatency(uint stream, out long latency);
        [PreserveSig] int SetInputMaxLatency(uint stream, long latency);
        [PreserveSig] int Flush();
        [PreserveSig] int Discontinuity(uint stream);
        [PreserveSig] int AllocateStreamingResources();
        [PreserveSig] int FreeStreamingResources();
        [PreserveSig] int GetInputStatus(uint stream, out uint flags);
        [PreserveSig] int ProcessInput(uint stream, IMediaBuffer buffer, uint flags, long timestamp, long timelength);
        [PreserveSig] int ProcessOutput(uint flags, uint count, [In, Out, MarshalAs(UnmanagedType.LPArray, SizeParamIndex = 1)] DmoOutputDataBuffer[] buffers, out uint status);
        [PreserveSig] int Lock(int lockIt);
    }

    [ComImport, Guid("59eff8b9-938c-4a26-82f2-95cb84cdc837"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMediaBuffer
    {
        [PreserveSig] int SetLength(uint length);
        [PreserveSig] int GetMaxLength(out uint maxLength);
        [PreserveSig] int GetBufferAndLength(IntPtr ppBuffer, IntPtr pcbLength);
    }

    [StructLayout(LayoutKind.Sequential)]
    struct DmoOutputDataBuffer
    {
        [MarshalAs(UnmanagedType.Interface)] public IMediaBuffer Buffer;
        public uint Status;
        public long Timestamp;
        public long Timelength;
    }

    // A fixed-size IMediaBuffer on unmanaged memory.
    [ComVisible(true)]
    class MediaBuffer : IMediaBuffer, IDisposable
    {
        public readonly IntPtr Data;
        readonly int max;
        public int Length;

        public MediaBuffer(int maxBytes) { max = maxBytes; Data = Marshal.AllocHGlobal(maxBytes); }

        public int SetLength(uint length) { if (length > max) return unchecked((int)0x80070057); Length = (int)length; return 0; }
        public int GetMaxLength(out uint maxLength) { maxLength = (uint)max; return 0; }
        public int GetBufferAndLength(IntPtr ppBuffer, IntPtr pcbLength)
        {
            if (ppBuffer != IntPtr.Zero) Marshal.WriteIntPtr(ppBuffer, Data);
            if (pcbLength != IntPtr.Zero) Marshal.WriteInt32(pcbLength, Length);
            return 0;
        }

        public void Dispose() { Marshal.FreeHGlobal(Data); }
    }

    class VoiceCaptureDsp : IDisposable
    {
        public const int Rate = 16000, Frame = 160; // 10 ms
        public const int Latency = Frame;           // output lags the input by one frame (measured, spike 0002)

        static readonly Guid CLSID_CWMAudioAEC = new Guid("745057c7-f353-4f2d-a7ee-58434477730e");
        static readonly Guid WMAAECMA = new Guid("6f52c567-0360-4bd2-9617-ccbf1421c939");
        const int SYSTEM_MODE = 2, DMO_SOURCE_MODE = 3, FEATURE_MODE = 5, FEATR_ECHO_LENGTH = 7, FEATR_NS = 8,
            FEATR_AGC = 9, FEATR_AES = 10, FEATR_CENTER_CLIP = 12, FEATR_NOISE_FILL = 13;
        const short VT_I4 = 3, VT_BOOL = 11;
        static readonly Guid MEDIATYPE_Audio = new Guid("73647561-0000-0010-8000-00aa00389b71");
        static readonly Guid MEDIASUBTYPE_PCM = new Guid("00000001-0000-0010-8000-00aa00389b71");
        static readonly Guid FORMAT_WaveFormatEx = new Guid("05589f81-c356-11ce-bf01-00aa0055595a");
        const uint InputFlags = 1 | 2 | 4; // SYNCPOINT | TIME | TIMELENGTH
        const uint DMO_OUTPUT_DATA_BUFFERF_INCOMPLETE = 0x01000000;
        const long FrameTime = 100000;     // 10 ms in 100 ns units

        // Output of the last Process call.
        public readonly short[] Output = new short[Rate];

        object dmo;
        IMediaObject mo;
        bool streaming, disposed;
        readonly MediaBuffer micBuf = new MediaBuffer(Frame * 2), refBuf = new MediaBuffer(Frame * 2), outBuf = new MediaBuffer(Rate * 2);
        readonly DmoOutputDataBuffer[] outs = new DmoOutputDataBuffer[1];
        long frames;

        // Creates and sets up the DSP; throws when it is missing or refuses the setup.
        public VoiceCaptureDsp()
        {
            try
            {
                dmo = Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_CWMAudioAEC, true));
                mo = (IMediaObject)dmo;
                var ps = (IPropertyStore)dmo;
                // every property is set explicitly: center clipping, noise fill and
                // noise suppression are on by default (spike 0002)
                SetI4(ps, SYSTEM_MODE, 0);            // SINGLE_CHANNEL_AEC
                SetBool(ps, DMO_SOURCE_MODE, false);  // filter mode
                SetBool(ps, FEATURE_MODE, true);
                SetI4(ps, FEATR_ECHO_LENGTH, 256);    // ms
                SetI4(ps, FEATR_AES, 1);
                SetBool(ps, FEATR_CENTER_CLIP, false);
                SetI4(ps, FEATR_NS, 0);               // AEC only: no noise suppression,
                SetBool(ps, FEATR_AGC, false);        // no gain control, no noise fill (#33)
                SetBool(ps, FEATR_NOISE_FILL, false);
                IntPtr mt = MediaType();
                try
                {
                    Check(mo.SetInputType(0, mt, 0), "SetInputType(mic)");
                    Check(mo.SetInputType(1, mt, 0), "SetInputType(reference)");
                    Check(mo.SetOutputType(0, mt, 0), "SetOutputType");
                }
                finally { Marshal.FreeCoTaskMem(Marshal.ReadIntPtr(mt, 80)); Marshal.FreeHGlobal(mt); }
                Check(mo.AllocateStreamingResources(), "AllocateStreamingResources");
                streaming = true;
            }
            catch (Exception) { Dispose(); throw; }
        }

        static void Check(int hr, string what) { if (hr < 0) throw new COMException(what + " failed", hr); }

        static void SetI4(IPropertyStore ps, int pid, int value) { SetValue(ps, pid, VT_I4, value); }
        static void SetBool(IPropertyStore ps, int pid, bool value) { SetValue(ps, pid, VT_BOOL, value ? -1 : 0); }

        static void SetValue(IPropertyStore ps, int pid, short vt, int value)
        {
            var key = new PropertyKey { fmtid = WMAAECMA, pid = pid };
            IntPtr pv = Marshal.AllocHGlobal(24);
            try
            {
                for (int i = 0; i < 24; i++) Marshal.WriteByte(pv, i, 0);
                Marshal.WriteInt16(pv, 0, vt);
                if (vt == VT_BOOL) Marshal.WriteInt16(pv, 8, (short)value); else Marshal.WriteInt32(pv, 8, value);
                Check(ps.SetValue(ref key, pv), "SetValue(pid " + pid + ")");
            }
            finally { Marshal.FreeHGlobal(pv); }
        }

        // DMO_MEDIA_TYPE (x64 layout, 88 bytes) for 16 kHz 16-bit PCM mono.
        static IntPtr MediaType()
        {
            IntPtr mt = Marshal.AllocHGlobal(88), wf = Marshal.AllocCoTaskMem(18);
            for (int i = 0; i < 88; i++) Marshal.WriteByte(mt, i, 0);
            Marshal.WriteInt16(wf, 0, 1); Marshal.WriteInt16(wf, 2, 1); Marshal.WriteInt32(wf, 4, Rate);
            Marshal.WriteInt32(wf, 8, Rate * 2); Marshal.WriteInt16(wf, 12, 2); Marshal.WriteInt16(wf, 14, 16); Marshal.WriteInt16(wf, 16, 0);
            Marshal.Copy(MEDIATYPE_Audio.ToByteArray(), 0, mt, 16);
            Marshal.Copy(MEDIASUBTYPE_PCM.ToByteArray(), 0, mt + 16, 16);
            Marshal.WriteInt32(mt, 32, 1);           // bFixedSizeSamples
            Marshal.WriteInt32(mt, 40, 2);           // lSampleSize
            Marshal.Copy(FORMAT_WaveFormatEx.ToByteArray(), 0, mt + 44, 16);
            Marshal.WriteInt32(mt, 72, 18);          // cbFormat
            Marshal.WriteIntPtr(mt, 80, wf);         // pbFormat
            return mt;
        }

        // Feeds one frame of microphone and reference; returns the number of
        // output samples now in Output. Throws a COMException on any DSP error
        // (e.g. DMO_E_NOTACCEPTING 0x80040204).
        public virtual int Process(short[] mic, short[] reference)
        {
            long ts = frames++ * FrameTime;
            Marshal.Copy(mic, 0, micBuf.Data, Frame); micBuf.Length = Frame * 2;
            Check(mo.ProcessInput(0, micBuf, InputFlags, ts, FrameTime), "ProcessInput(mic)");
            Marshal.Copy(reference, 0, refBuf.Data, Frame); refBuf.Length = Frame * 2;
            Check(mo.ProcessInput(1, refBuf, InputFlags, ts, FrameTime), "ProcessInput(reference)");
            int n = 0;
            uint status;
            do
            {
                outBuf.Length = 0;
                outs[0].Buffer = outBuf; outs[0].Status = 0;
                int hr = mo.ProcessOutput(0, 1, outs, out status);
                Check(hr, "ProcessOutput");
                int k = Math.Min(outBuf.Length / 2, Output.Length - n);
                if (k > 0) { Marshal.Copy(outBuf.Data, Output, n, k); n += k; }
                if (hr == 1) break; // S_FALSE: no output
            } while ((outs[0].Status & DMO_OUTPUT_DATA_BUFFERF_INCOMPLETE) != 0 && n < Output.Length);
            outs[0].Buffer = null;
            return n;
        }

        public void Dispose()
        {
            if (disposed) return;
            disposed = true;
            if (mo != null && streaming) { try { mo.FreeStreamingResources(); } catch (Exception) { } }
            streaming = false;
            if (dmo != null) { try { Marshal.ReleaseComObject(dmo); } catch (Exception) { } }
            dmo = null; mo = null;
            micBuf.Dispose(); refBuf.Dispose(); outBuf.Dispose();
        }
    }
}
