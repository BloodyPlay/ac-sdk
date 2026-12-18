// Private x86 Direct3D process. Only this process loads the local AcTools assemblies.
// The SDK owns the scene and input. AcTools owns rendering, outlines and picking.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Linq;
using System.Text;
using AcTools.Kn5File;
using AcTools.Numerics;
using AcTools.Render.Base.Objects;
using AcTools.Render.Forward;
using AcTools.Render.Kn5Specific.Objects;
using AcTools.Render.Kn5SpecificForwardDark;
using AcTools.Render.Kn5SpecificForwardDark.Lights;
using AcTools.Render.Kn5SpecificForwardDark.Materials;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using SlimDX;
using SlimDX.Direct3D11;

class Change {
  public uint id;
  public string name;
  public float a;
  public float[] c;
}

class Frame {
  public Profile profile;
  public int width, height, selected;
  public float fov, exposure;
  public float[] eye, target, pick;
  public bool wire, ground, shadows, refine;
  public int[] hidden;
  public Dictionary<int,float[]> pose;
  public Dictionary<string,float[]> lamps;
  public Change[] changes;
  public string[] textures;
}

class Profile {
  public string room;
  public JObject settings;
}

class ShowroomHost : IDisposable {
  readonly DarkKn5ObjectRenderer renderer;
  readonly IKn5 model;
  readonly Dictionary<int, IKn5RenderableObject> objects = new Dictionary<int, IKn5RenderableObject>();
  readonly Dictionary<Kn5Node, int> indices = new Dictionary<Kn5Node, int>();
  readonly Dictionary<int, Matrix> rest = new Dictionary<int, Matrix>();
  readonly Dictionary<int, bool> enabled = new Dictionary<int, bool>();
  readonly string folder;
  readonly MemoryMappedViewAccessor output;
  Texture2D staging;
  Vector3 offset;
  float exposure = 1.189f;
  bool shadows = true, ground = true;
  string showroom;

  static Vector3 Point(float[] v) {
    // SetCamera accepts world coordinates in the same orientation as the editor.
    return new Vector3(v[0], v[1], v[2]);
  }

  void Index(Kn5Node n) {
    if (n.NodeClass != Kn5NodeClass.Base) indices[n] = indices.Count;
    if (n.Children != null) foreach (var child in n.Children) Index(child);
  }

  public ShowroomHost(string file, MemoryMappedViewAccessor pixels) {
    folder = Path.GetDirectoryName(file);
    output = pixels;
    model = Kn5.FromFile(file);
    Index(model.RootNode);
    renderer = new DarkKn5ObjectRenderer(CarDescription.FromKn5(model, folder)) {
      AutoRotate = false, AutoAdjustTarget = false, UseInterpolationCamera = false,
      UseSprite = false, VisibleUi = false, AsyncTexturesLoading = false,
      AsyncOverridesLoading = false, LiveReload = false, UseSsaa = false,
      UseMsaa = false, EnableShadows = true, AnyGround = true,
      IsWireframeColored = true, WireframeColor = Color.White, WireframeBrightness = 2.5f
    };
    Configure(new JObject());
  }

  static Color ReadColor(JObject p, string key, Color fallback) {
    var s = (string)p[key];
    if (String.IsNullOrEmpty(s)) return fallback;
    s = s.TrimStart('#');
    if (s.Length == 6) s = "FF" + s;
    return Color.FromArgb(Convert.ToInt32(s, 16));
  }

  // Apply every supported setting even when omitted, so a previous scene's
  // light sources, tone curve or colour grading never leak into the next.
  void Configure(JObject p) {
    var r = renderer;
    r.AmbientDown = ReadColor(p, "AmbientDownColor", Color.FromArgb(186,186,186));
    r.AmbientUp = ReadColor(p, "AmbientUpColor", Color.FromArgb(226,226,226));
    r.BackgroundColor = ReadColor(p, "BackgroundColor", Color.White);
    r.LightColor = ReadColor(p, "LightColor", Color.White);
    r.AmbientBrightness = (float?)p["AmbientBrightness"] ?? 1.58f;
    r.BackgroundBrightness = (float?)p["BackgroundBrightness"] ?? 1f;
    r.LightBrightness = (float?)p["LightBrightness"] ?? 1.27f;
    r.Light = AcTools.Render.Base.Utils.MathF.ToVector3Deg(
        (float?)p["Light\u03b8"] ?? 50f, (float?)p["Light\u03c6"] ?? 104f);
    r.MaterialsReflectiveness = (float?)p["MaterialsReflectiveness"] ?? 1f;
    r.CubemapAmbient = (float?)p["CubemapAmbientValue"] ?? .5f;
    r.CubemapAmbientWhite = (bool?)p["CubemapAmbientWhite"] ?? true;
    r.CubemapReflectionMapSize = Math.Max(64, Math.Min(2048, (int?)p["CubemapReflectionMapSize"] ?? 1024));
    r.CubemapReflectionFacesPerFrame = Math.Max(1, Math.Min(6, (int?)p["CubemapReflectionFacesPerFrame"] ?? 2));
    r.ReflectionCubemapAtCamera = (bool?)p["ReflectionCubemapAtCamera"] ?? false;
    r.ReflectionsWithShadows = (bool?)p["ReflectionsWithShadows"] ?? false;
    r.ReflectionsWithMultipleLights = (bool?)p["ReflectionsWithMultipleLights"] ?? false;
    r.ShadowMapSize = Math.Max(128, Math.Min(4096, (int?)p["ShadowMapSize"] ?? 2048));
    r.CarShadowsOpacity = (float?)p["CarShadowsOpacity"] ?? 1f;
    r.UseCorrectAmbientShadows = ((int?)p["CarAmbientShadowsMode"] ?? 0) > 0;
    r.BlurCorrectAmbientShadows = ((int?)p["CarAmbientShadowsMode"] ?? 0) > 1;
    r.UsePcss = (bool?)p["UsePcss"] ?? false;
    r.PcssSceneScale = (float?)p["PcssSceneScale"] ?? .06f;
    r.PcssLightScale = (float?)p["PcssLightScale"] ?? 2f;
    r.FlatMirror = (bool?)p["FlatMirror"] ?? false;
    r.FlatMirrorBlurred = (bool?)p["FlatMirrorBlurred"] ?? true;
    r.FlatMirrorBlurMuiltiplier = (float?)p["FlatMirrorBlurMuiltiplier"] ?? 1f;
    r.FlatMirrorReflectiveness = (float?)p["FlatMirrorReflectiveness"] ?? .6f;
    r.FlatMirrorReflectedLight = (bool?)p["FlatMirrorReflectedLight"] ?? false;
    r.UseBloom = (bool?)p["UseBloom"] ?? true;
    r.BloomRadiusMultiplier = (float?)p["BloomRadiusMultiplier"] ?? 1f;
    r.UseDither = (bool?)p["UseDither"] ?? true;
    r.UseFxaa = (bool?)p["UseFxaa"] ?? false;
    r.UseSmaa = (bool?)p["UseSmaa"] ?? false;
    r.UseSslr = (bool?)p["UseSslr"] ?? false;
    r.AoType = (AoType)((int?)p["AoType"] ?? 1);
    r.AoOpacity = (float?)p["AoOpacity"] ?? (float?)p["SsaoOpacity"] ?? .3f;
    r.AoRadius = (float?)p["AoRadius"] ?? 1f;
    r.UseAo = (bool?)p["UseAo"] ?? false;
    r.ToneMapping = (ToneMappingFn)((int?)p["ToneMapping"] ?? 1);
    r.ToneWhitePoint = (float?)p["ToneWhitePoint"] ?? 1.66f;
    r.ToneGamma = (float?)p["ToneGamma"] ?? 1f;
    r.UseDof = (bool?)p["UseDof"] ?? true;
    r.UseAccumulationDof = (bool?)p["UseAccumulationDof"] ?? true;
    r.AccumulationDofBokeh = (bool?)p["AccumulationDofBokeh"] ?? false;
    r.DofFocusPlane = (float?)p["DofFocusPlane"] ?? 1.6f;
    r.DofScale = (float?)p["DofScale"] ?? 1f;
    r.AccumulationDofApertureSize = (float?)p["AccumulationDofApertureSize"] ?? 0f;
    r.AccumulationDofIterations = Math.Max(1, Math.Min(256, (int?)p["AccumulationDofIterations"] ?? 40));
    string lut = (string)p["GradingPng"];
    r.ColorGradingData = lut == null ? null : Convert.FromBase64String(lut);
    r.UseColorGrading = lut != null;
    exposure = (float?)p["ToneExposure"] ?? 1.189f;
    shadows = (bool?)p["EnableShadows"] ?? true;
    ground = (bool?)p["AnyGround"] ?? true;
  }

  void LoadProfile(Profile profile) {
    if (showroom != profile.room) {
      // Drop the previous KN5 before allocating another large scene in x86.
      if (showroom != null) renderer.SetShowroom(null);
      GC.Collect();
      GC.WaitForPendingFinalizers();
      if (profile.room != null) renderer.SetShowroom(profile.room);
      showroom = profile.room;
    }
    Configure(profile.settings);
    renderer.RemoveLights(DarkLightTag.Extra);
    var extra = profile.settings["ExtraLights"] as JArray;
    if (extra != null && extra.Count > 0)
      renderer.DeserializeLights(DarkLightTag.Extra, extra.OfType<JObject>());
    renderer.DeviceContextHolder.RaiseSceneUpdated();
  }

  void Start() {
    renderer.Initialize();
    var car = renderer.CarNode;
    foreach (var item in car.Meshes) {
      int id;
      if (!indices.TryGetValue(item.OriginalNode, out id)) continue;
      objects[id] = item;
      enabled[id] = item.IsEnabled;
      rest[id] = item.ParentMatrix;
    }
    // Keep CM's placement on the ground, including when switching cameras.
    var m = car.RootObject.Matrix;
    offset = new Vector3(m.M41, m.M42, m.M43);
  }

  void Apply(Frame f) {
    if (f.profile != null) LoadProfile(f.profile);
    renderer.EnableShadows = f.shadows && shadows;
    renderer.AnyGround = f.ground && ground;
    renderer.WireframeMode = f.wire ? WireframeMode.LinesOnly : WireframeMode.Disabled;
    renderer.ToneExposure = exposure * f.exposure;
    renderer.SetCamera(Point(f.eye) + offset, Point(f.target) + offset, f.fov, 0);
    if (f.hidden != null) {
      var hide = new HashSet<int>(f.hidden);
      foreach (var kv in objects) kv.Value.IsEnabled = enabled[kv.Key] && !hide.Contains(kv.Key);
    }
    if (f.pose != null) {
      var origin = Matrix.Translation(offset);
      foreach (var kv in f.pose) {
        IKn5RenderableObject obj;
        if (!objects.TryGetValue(kv.Key, out obj)) continue;
        var d = Matrix.Identity;
        for (int j = 0; j < 16; ++j) d[j / 4, j % 4] = kv.Value[j];
        obj.ParentMatrix = rest[kv.Key] * Matrix.Translation(-offset) * d * origin;
      }
    }
    if (f.lamps != null) {
      foreach (var obj in objects.Values) {
        float[] v;
        var lamp = f.lamps.TryGetValue(obj.OriginalNode.Name, out v)
            ? new Vector3(v[0],v[1],v[2]) : (Vector3?)null;
        obj.DynamicMaterialParams.Emissive.Set(lamp, TimeSpan.FromTicks(1));
      }
    }
    if (f.changes != null) foreach (var change in f.changes) {
      renderer.UpdateMaterialPropertyA(model, change.id, change.name, change.a);
      var c = change.c;
      renderer.UpdateMaterialPropertyC(model, change.id, change.name, new Vec3(c[0],c[1],c[2]));
    }
    if (f.textures != null) for (int i = 0; i < f.textures.Length; ++i) {
      var data = File.ReadAllBytes(Path.Combine(folder, i + ".texture"));
      renderer.CarNode.OverrideTexture(renderer.DeviceContextHolder, f.textures[i], data);
    }
    if (f.pose != null || f.hidden != null || f.lamps != null || f.changes != null || f.textures != null)
      renderer.DeviceContextHolder.RaiseSceneUpdated();
    IKn5RenderableObject sel;
    objects.TryGetValue(f.selected, out sel);
    renderer.SelectedObject = sel;
  }

  // Read back the renderer's final, post-processed target. No colour conversion.
  unsafe void CopyFrame() {
    var src = renderer.RenderBuffer;
    var desc = src.Description;
    if (desc.Format != SlimDX.DXGI.Format.R8G8B8A8_UNorm || desc.SampleDescription.Count != 1)
      throw new InvalidOperationException("Unsupported Custom Showroom output " + desc.Format);
    if (staging == null || staging.Description.Width != desc.Width || staging.Description.Height != desc.Height) {
      if (staging != null) staging.Dispose();
      desc.Usage = ResourceUsage.Staging;
      desc.BindFlags = BindFlags.None;
      desc.OptionFlags = ResourceOptionFlags.None;
      desc.CpuAccessFlags = CpuAccessFlags.Read;
      staging = new Texture2D(renderer.Device, desc);
    }
    var ctx = renderer.DeviceContext;
    ctx.CopyResource(src, staging);
    var box = ctx.MapSubresource(staging, 0, MapMode.Read, MapFlags.None);
    try {
      int stride = checked(desc.Width * 4);
      if ((long)stride * desc.Height > output.Capacity) throw new InvalidDataException("Frame too large");
      byte* dst = null;
      output.SafeMemoryMappedViewHandle.AcquirePointer(ref dst);
      try {
        byte* data = (byte*)box.Data.DataPointer;
        for (int y = 0; y < desc.Height; y++)
          System.Buffer.MemoryCopy(data + y * box.RowPitch, dst + y * stride, stride, stride);
      } finally { output.SafeMemoryMappedViewHandle.ReleasePointer(); }
    } finally { ctx.UnmapSubresource(staging, 0); }
  }

  bool started;
  public object Draw(Frame f) {
    if (f.refine) {
      // CM accumulates samples while the camera is still. Don't reset it with SetCamera.
      for (int i = 0; i < 4 && renderer.AccumulatedFrame < renderer.AccumulationDofIterations; i++)
        renderer.Draw();
      CopyFrame();
      return new { samples = renderer.AccumulatedFrame, limit = renderer.AccumulationDofIterations };
    }
    renderer.Width = f.width;
    renderer.Height = f.height;
    bool first = !started;
    if (first) { Start(); started = true; }
    Apply(f);
    renderer.IsDirty = true;
    if (first || f.profile != null) {
      renderer.ForceUpdateWholeCubemapAtOnce = true;
      renderer.Draw();
      renderer.ForceUpdateWholeCubemapAtOnce = false;
    }
    if (f.pick != null || f.lamps != null) renderer.Draw();
    int hit = -1;
    float[] point = null;
    if (f.pick != null) {
      var pixel = new Vector2(f.pick[0] * f.width, f.pick[1] * f.height);
      renderer.OnClick(pixel);
      var selected = renderer.SelectedObject;
      if (selected != null && indices.ContainsKey(selected.OriginalNode)) {
        hit = indices[selected.OriginalNode];
        var ray = renderer.Camera.GetPickingRay(pixel, new Vector2(f.width, f.height));
        var distance = selected.CheckIntersection(ray);
        if (distance.HasValue) {
          var p = ray.Position + ray.Direction * distance.Value - offset;
          point = new[] { p.X, p.Y, p.Z };
        }
      }
    }
    renderer.Draw();
    CopyFrame();
    return new { hit, point, samples = renderer.AccumulatedFrame,
      limit = renderer.AccumulationMode ? renderer.AccumulationDofIterations : 0 };
  }

  public void Dispose() {
    if (staging != null) staging.Dispose();
    // Switching environment can close stdin before the first frame initializes D3D.
    if (started) renderer.Dispose();
  }

  [STAThread]
  static int Main(string[] args) {
    var reply = Console.Out;
    Console.SetOut(TextWriter.Null);
    try {
      Console.InputEncoding = new UTF8Encoding(false);
      using (var map = MemoryMappedFile.OpenExisting(args[1], MemoryMappedFileRights.ReadWrite))
      using (var pixels = map.CreateViewAccessor())
      using (var host = new ShowroomHost(args[0], pixels)) {
        string line;
        while ((line = Console.ReadLine()) != null) {
          var request = JsonConvert.DeserializeObject<Frame>(line);
          reply.WriteLine(JsonConvert.SerializeObject(host.Draw(request)));
          reply.Flush();
        }
      }
      return 0;
    } catch (Exception e) {
      Console.Error.WriteLine(e);
      return 1;
    }
  }
}
