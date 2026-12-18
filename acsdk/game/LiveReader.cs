// Read the Direct3D texture explicitly shared by the AC SDK Live CSP app.
// The helper does not load the game or run shaders. Pixel rows are copied as-is.
using System;
using System.IO;
using System.IO.MemoryMappedFiles;
using SlimDX.Direct3D11;

sealed class LiveReader : IDisposable {
  readonly Device device = new Device(DriverType.Hardware);
  Texture2D source, staging;
  uint current;

  unsafe void Read(uint handle, MemoryMappedViewAccessor output) {
    if (handle == 0) throw new InvalidDataException("CSP has no frame yet");
    if (current != handle || source == null) {
      if (source != null) source.Dispose();
      source = null;
      source = device.OpenSharedResource<Texture2D>(new IntPtr(unchecked((int)handle)));
      current = handle;
    }
    var desc = source.Description;
    int stride = checked(desc.Width * 4);
    if (desc.Format != SlimDX.DXGI.Format.R8G8B8A8_UNorm || desc.SampleDescription.Count != 1)
      throw new InvalidDataException("Unexpected CSP pixel format: " + desc.Format);
    if ((long)stride * desc.Height > output.Capacity)
      throw new InvalidDataException("Frame exceeds the live preview buffer");
    if (staging == null || staging.Description.Width != desc.Width || staging.Description.Height != desc.Height) {
      if (staging != null) staging.Dispose();
      desc.Usage = ResourceUsage.Staging;
      desc.BindFlags = BindFlags.None;
      desc.OptionFlags = ResourceOptionFlags.None;
      desc.CpuAccessFlags = CpuAccessFlags.Read;
      staging = new Texture2D(device, desc);
    }
    var ctx = device.ImmediateContext;
    ctx.CopyResource(source, staging);
    var box = ctx.MapSubresource(staging, 0, MapMode.Read, MapFlags.None);
    try {
      byte* dst = null;
      output.SafeMemoryMappedViewHandle.AcquirePointer(ref dst);
      try {
        byte* data = (byte*)box.Data.DataPointer;
        if (box.RowPitch == stride) {
          long length = (long)stride * desc.Height;
          System.Buffer.MemoryCopy(data, dst, length, length);
        } else {
          for (int y = 0; y < desc.Height; ++y)
            System.Buffer.MemoryCopy(data + y * box.RowPitch, dst + y * stride, stride, stride);
        }
      } finally { output.SafeMemoryMappedViewHandle.ReleasePointer(); }
    } finally { ctx.UnmapSubresource(staging, 0); }
    Console.WriteLine("{0} {1}", desc.Width, desc.Height);
  }

  public void Dispose() {
    if (source != null) source.Dispose();
    if (staging != null) staging.Dispose();
    device.Dispose();
  }

  static int Main(string[] args) {
    try {
      using (var map = MemoryMappedFile.OpenExisting(args[0], MemoryMappedFileRights.ReadWrite))
      using (var output = map.CreateViewAccessor())
      using (var reader = new LiveReader()) {
        string line;
        while ((line = Console.ReadLine()) != null) {
          reader.Read(uint.Parse(line), output);
          Console.Out.Flush();
        }
      }
      return 0;
    } catch (Exception e) {
      Console.WriteLine("ERROR " + e.Message.Replace('\r', ' ').Replace('\n', ' '));
      return 1;
    }
  }
}
