using System.Runtime.InteropServices;

namespace CuvetteStudio.Core.Services;

public sealed record GraphicsAdapterInfo(int Index, string Name, uint VendorId, ulong DedicatedVideoMemory);

/// <summary>Selects the same DXGI adapter index that ONNX Runtime DirectML uses.</summary>
public static class GraphicsAdapterService
{
    private const uint VendorNvidia = 0x10DE;
    private const uint DxgiAdapterFlagSoftware = 2;

    public static IReadOnlyList<GraphicsAdapterInfo> GetHardwareAdapters()
    {
        if (!OperatingSystem.IsWindows()) return Array.Empty<GraphicsAdapterInfo>();
        var adapters = new List<GraphicsAdapterInfo>();
        var factory = IntPtr.Zero;
        try
        {
            var iid = new Guid("770aae78-f26f-4dba-a829-253c83d1b387"); // IDXGIFactory1
            if (CreateDXGIFactory1(ref iid, out factory) < 0 || factory == IntPtr.Zero)
                return adapters;
            var factoryTable = Marshal.ReadIntPtr(factory);
            var enumPointer = Marshal.ReadIntPtr(factoryTable, 12 * IntPtr.Size); // IDXGIFactory1::EnumAdapters
            var enumAdapters = Marshal.GetDelegateForFunctionPointer<EnumAdapters1Delegate>(enumPointer);
            for (uint index = 0; ; index++)
            {
                var adapter = IntPtr.Zero;
                try
                {
                    if (enumAdapters(factory, index, out adapter) < 0 || adapter == IntPtr.Zero) break;
                    var adapterTable = Marshal.ReadIntPtr(adapter);
                    var descPointer = Marshal.ReadIntPtr(adapterTable, 10 * IntPtr.Size); // IDXGIAdapter1::GetDesc1
                    var getDesc = Marshal.GetDelegateForFunctionPointer<GetDesc1Delegate>(descPointer);
                    if (getDesc(adapter, out var desc) < 0 || (desc.Flags & DxgiAdapterFlagSoftware) != 0) continue;
                    var name = (desc.Description ?? $"DXGI 设备 {index}").Trim().TrimEnd('\0');
                    adapters.Add(new GraphicsAdapterInfo(unchecked((int)index), name, desc.VendorId,
                        desc.DedicatedVideoMemory.ToUInt64()));
                }
                finally
                {
                    if (adapter != IntPtr.Zero) Marshal.Release(adapter);
                }
            }
        }
        catch
        {
            // Adapter discovery is advisory. ONNX Runtime still gets a chance to initialize,
            // and its normal CPU fallback remains available on unusual systems.
        }
        finally
        {
            if (factory != IntPtr.Zero) Marshal.Release(factory);
        }
        return adapters;
    }

    public static GraphicsAdapterInfo? SelectPreferredAdapter() => GetHardwareAdapters()
        .OrderByDescending(a => a.VendorId == VendorNvidia)
        .ThenByDescending(a => a.DedicatedVideoMemory)
        .ThenBy(a => a.Index)
        .FirstOrDefault();

    [DllImport("dxgi.dll")]
    private static extern int CreateDXGIFactory1(ref Guid riid, out IntPtr factory);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate int EnumAdapters1Delegate(IntPtr factory, uint index, out IntPtr adapter);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate int GetDesc1Delegate(IntPtr adapter, out DxgiAdapterDesc1 desc);

    [StructLayout(LayoutKind.Sequential)]
    private struct Luid
    {
        public uint LowPart;
        public int HighPart;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct DxgiAdapterDesc1
    {
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string Description;
        public uint VendorId;
        public uint DeviceId;
        public uint SubSysId;
        public uint Revision;
        public UIntPtr DedicatedVideoMemory;
        public UIntPtr DedicatedSystemMemory;
        public UIntPtr SharedSystemMemory;
        public Luid AdapterLuid;
        public uint Flags;
    }
}
