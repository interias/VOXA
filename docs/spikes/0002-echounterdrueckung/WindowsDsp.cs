// Candidate A: the Windows Voice Capture DSP (CLSID_CWMAudioAEC) as a DirectX
// Media Object in filter mode (MFPKEY_WMAAECMA_DMO_SOURCE_MODE = FALSE): the
// caller hands in the microphone (input stream 0) and the reference
// (input stream 1) buffers itself via IMediaObject::ProcessInput and pulls the
// echo-cancelled microphone from output stream 0. No audio device is opened.
// Part of the AEC spike (docs/spikes/0002-echounterdrueckung.md), C# 5.
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

namespace AecSpike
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

    [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int GetAt(uint index, out PropKey key);
        [PreserveSig] int GetValue(ref PropKey key, IntPtr pv);
        [PreserveSig] int SetValue(ref PropKey key, IntPtr pv);
        [PreserveSig] int Commit();
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PropKey { public Guid Fmtid; public int Pid; }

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

    // Echo-cancels a whole 16 kHz mono signal pair with the Voice Capture DSP.
    class WindowsDsp : IAec
    {
        static readonly Guid CLSID_CWMAudioAEC = new Guid("745057c7-f353-4f2d-a7ee-58434477730e");
        static readonly Guid WMAAECMA = new Guid("6f52c567-0360-4bd2-9617-ccbf1421c939");
        public const int SYSTEM_MODE = 2, DMO_SOURCE_MODE = 3, FEATURE_MODE = 5, FEATR_FRAME_SIZE = 6,
            FEATR_ECHO_LENGTH = 7, FEATR_NS = 8, FEATR_AGC = 9, FEATR_AES = 10, FEATR_VAD = 11,
            FEATR_CENTER_CLIP = 12, FEATR_NOISE_FILL = 13, QUALITY_METRICS = 15;
        const short VT_I4 = 3, VT_BOOL = 11;
        static readonly Guid MEDIATYPE_Audio = new Guid("73647561-0000-0010-8000-00aa00389b71");
        static readonly Guid MEDIASUBTYPE_PCM = new Guid("00000001-0000-0010-8000-00aa00389b71");
        static readonly Guid FORMAT_WaveFormatEx = new Guid("05589f81-c356-11ce-bf01-00aa0055595a");
        const uint DMO_INPUT_DATA_BUFFERF_SYNCPOINT = 1, DMO_INPUT_DATA_BUFFERF_TIME = 2, DMO_INPUT_DATA_BUFFERF_TIMELENGTH = 4;
        const uint DMO_OUTPUT_DATA_BUFFERF_INCOMPLETE = 0x01000000;

        public const int Rate = 16000, Frame = 160; // 10 ms

        readonly int echoLengthMs, aes;
        readonly bool centerClip;
        public string Name { get; private set; }

        // Feeds no reference buffer while the reference is "absent" (no
        // loopback packets) instead of zeros; see Bench, scenario silence.
        public bool[] ReferenceAbsent;
        // HRESULT of the first refused mic buffer (0: none); processing stops there.
        public int InputRefused;
        // Rate of the mic clock relative to the reference clock, reflected in the
        // buffer timestamps (1: nominal stamps on one clock).
        public double MicClockRatio = 1;

        public WindowsDsp(int echoLengthMs, int aes, bool centerClip)
        {
            this.echoLengthMs = echoLengthMs; this.aes = aes; this.centerClip = centerClip;
            Name = "Windows-DSP (Echo " + echoLengthMs + " ms, AES " + aes + (centerClip ? ", CenterClip" : "") + ")";
        }

        public static object Create()
        {
            Type t = Type.GetTypeFromCLSID(CLSID_CWMAudioAEC, true);
            return Activator.CreateInstance(t);
        }

        static void Check(int hr, string what)
        {
            if (hr < 0) throw new COMException(what + " failed", hr);
        }

        public static void SetI4(IPropertyStore ps, int pid, int value) { SetValue(ps, pid, VT_I4, value); }
        public static void SetBool(IPropertyStore ps, int pid, bool value) { SetValue(ps, pid, VT_BOOL, value ? -1 : 0); }

        static void SetValue(IPropertyStore ps, int pid, short vt, int value)
        {
            var key = new PropKey { Fmtid = WMAAECMA, Pid = pid };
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

        // Lists the property keys of the DSP with type and value (probe).
        public static List<string> DescribeProperties(IPropertyStore ps)
        {
            var list = new List<string>();
            uint n;
            Check(ps.GetCount(out n), "GetCount");
            IntPtr pv = Marshal.AllocHGlobal(24);
            try
            {
                for (uint i = 0; i < n; i++)
                {
                    PropKey key;
                    Check(ps.GetAt(i, out key), "GetAt");
                    for (int b = 0; b < 24; b++) Marshal.WriteByte(pv, b, 0);
                    int hr = ps.GetValue(ref key, pv);
                    short vt = Marshal.ReadInt16(pv, 0);
                    string val = hr < 0 ? "hr=0x" + hr.ToString("X8") : vt == VT_BOOL ? Marshal.ReadInt16(pv, 8).ToString()
                        : vt == VT_I4 ? Marshal.ReadInt32(pv, 8).ToString() : "(vt " + vt + ")";
                    list.Add(key.Fmtid + " pid " + key.Pid + " vt " + vt + " = " + val);
                }
            }
            finally { Marshal.FreeHGlobal(pv); }
            return list;
        }

        // DMO_MEDIA_TYPE (x64 layout, 88 bytes) for 16-bit PCM mono at rate.
        static IntPtr MediaType(int rate)
        {
            IntPtr mt = Marshal.AllocHGlobal(88), wf = Marshal.AllocCoTaskMem(18);
            for (int i = 0; i < 88; i++) Marshal.WriteByte(mt, i, 0);
            Marshal.WriteInt16(wf, 0, 1); Marshal.WriteInt16(wf, 2, 1); Marshal.WriteInt32(wf, 4, rate);
            Marshal.WriteInt32(wf, 8, rate * 2); Marshal.WriteInt16(wf, 12, 2); Marshal.WriteInt16(wf, 14, 16); Marshal.WriteInt16(wf, 16, 0);
            Marshal.Copy(MEDIATYPE_Audio.ToByteArray(), 0, mt, 16);
            Marshal.Copy(MEDIASUBTYPE_PCM.ToByteArray(), 0, mt + 16, 16);
            Marshal.WriteInt32(mt, 32, 1);           // bFixedSizeSamples
            Marshal.WriteInt32(mt, 40, 2);           // lSampleSize
            Marshal.Copy(FORMAT_WaveFormatEx.ToByteArray(), 0, mt + 44, 16);
            Marshal.WriteInt32(mt, 72, 18);          // cbFormat
            Marshal.WriteIntPtr(mt, 80, wf);         // pbFormat
            return mt;
        }

        static void FreeMediaType(IntPtr mt) { Marshal.FreeCoTaskMem(Marshal.ReadIntPtr(mt, 80)); Marshal.FreeHGlobal(mt); }

        public short[] Process(short[] mic, short[] reference)
        {
            InputRefused = 0;
            object dmo = Create();
            var mo = (IMediaObject)dmo;
            var ps = (IPropertyStore)dmo;
            SetI4(ps, SYSTEM_MODE, 0);               // SINGLE_CHANNEL_AEC
            SetBool(ps, DMO_SOURCE_MODE, false);     // filter mode
            SetBool(ps, FEATURE_MODE, true);
            SetI4(ps, FEATR_NS, 0);                  // AEC only: no noise suppression,
            SetBool(ps, FEATR_AGC, false);           // no gain control (out of scope of #33)
            SetI4(ps, FEATR_AES, aes);
            SetBool(ps, FEATR_CENTER_CLIP, centerClip);
            SetBool(ps, FEATR_NOISE_FILL, false);
            SetI4(ps, FEATR_ECHO_LENGTH, echoLengthMs);

            IntPtr mt = MediaType(Rate);
            try
            {
                Check(mo.SetInputType(0, mt, 0), "SetInputType(mic)");
                Check(mo.SetInputType(1, mt, 0), "SetInputType(reference)");
                Check(mo.SetOutputType(0, mt, 0), "SetOutputType");
            }
            finally { FreeMediaType(mt); }
            Check(mo.AllocateStreamingResources(), "AllocateStreamingResources");

            var outList = new List<short>(mic.Length + Rate);
            var micBuf = new MediaBuffer(Frame * 2);
            var refBuf = new MediaBuffer(Frame * 2);
            var outBuf = new MediaBuffer(Rate * 2);
            var outs = new DmoOutputDataBuffer[1];
            var tmp = new short[Rate];
            int frames = mic.Length / Frame;
            try
            {
                for (int k = 0; k < frames; k++)
                {
                    long ts = (long)k * Frame * 10000000L / Rate, len = Frame * 10000000L / Rate;
                    // the mic clock may run at MicClockRatio of the reference clock: its buffers then span more (or less) time
                    long micTs = (long)Math.Round(ts / MicClockRatio), micLen = (long)Math.Round(len / MicClockRatio);
                    uint flags = DMO_INPUT_DATA_BUFFERF_SYNCPOINT | DMO_INPUT_DATA_BUFFERF_TIME | DMO_INPUT_DATA_BUFFERF_TIMELENGTH;
                    Marshal.Copy(mic, k * Frame, micBuf.Data, Frame); micBuf.Length = Frame * 2;
                    int hrIn = mo.ProcessInput(0, micBuf, flags, micTs, micLen);
                    if (hrIn < 0) { InputRefused = hrIn; break; }
                    if (ReferenceAbsent == null || !ReferenceAbsent[k * Frame])
                    {
                        Marshal.Copy(reference, k * Frame, refBuf.Data, Frame); refBuf.Length = Frame * 2;
                        Check(mo.ProcessInput(1, refBuf, flags, ts, len), "ProcessInput(reference)");
                    }
                    uint status;
                    do
                    {
                        outBuf.Length = 0;
                        outs[0].Buffer = outBuf; outs[0].Status = 0;
                        int hr = mo.ProcessOutput(0, 1, outs, out status);
                        Check(hr, "ProcessOutput");
                        int n = outBuf.Length / 2;
                        if (n > 0) { Marshal.Copy(outBuf.Data, tmp, 0, n); for (int i = 0; i < n; i++) outList.Add(tmp[i]); }
                        if (hr == 1) break; // S_FALSE: no output
                    } while ((outs[0].Status & DMO_OUTPUT_DATA_BUFFERF_INCOMPLETE) != 0);
                }
            }
            finally
            {
                mo.FreeStreamingResources();
                micBuf.Dispose(); refBuf.Dispose(); outBuf.Dispose();
                Marshal.ReleaseComObject(dmo);
            }
            var result = new short[mic.Length];
            for (int i = 0; i < result.Length && i < outList.Count; i++) result[i] = outList[i];
            return result;
        }
    }
}
