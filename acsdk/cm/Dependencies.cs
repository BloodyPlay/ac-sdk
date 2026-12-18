using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;

// Use only renderer dependencies from the user's local installation.
internal static class Dependencies {
    public static void Main(string[] args) {
        var cm = Assembly.ReflectionOnlyLoadFrom(Path.GetFullPath(args[0]));
        foreach (var name in new[] {
            "AcTools", "AcTools.ExtraKn5Utils", "AcTools.Render", "Newtonsoft.Json", "SlimDX",
            "StringBasedFilter", "NBidi", "K4os.Compression.LZ4", "xxHashSharp",
            "Nvidia.TextureTools.Compress"
        }) {
            string key = (name == "SlimDX" || name == "Nvidia.TextureTools.Compress" ? "costura32." : "costura.")
                    + name.ToLowerInvariant() + ".dll.compressed";
            using (var stream = cm.GetManifestResourceStream(key)) {
                if (stream == null) continue;
                using (var dll = new DeflateStream(stream, CompressionMode.Decompress))
                using (var output = File.Create(name + ".dll")) dll.CopyTo(output);
            }
        }
    }
}
