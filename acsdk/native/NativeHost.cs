// Isolated Direct3D 11 renderer. The installed game supplies Kunos bytecode.
// All scene geometry, texture uploads and overrides belong to the editor.
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using SlimDX;
using SlimDX.Direct3D11;
using SlimDX.D3DCompiler;
using Buffer = SlimDX.Direct3D11.Buffer;
using Format = SlimDX.DXGI.Format;
using Sample = SlimDX.DXGI.SampleDescription;
using Filter = SlimDX.Direct3D11.Filter;
using Topology = SlimDX.Direct3D11.PrimitiveTopology;

class Change { public int id; public string name; public float a; public float[] c; }
class Frame {
  public Scene update;
  public int width, height, selected, lighting;
  public int msaaMode, page;
  public float fov, exposure;
  public float reflections=1, fill=1, softness=1;
  public float bloom;
  public float ssao, contact, aoRadius=.16f, contactLength=.18f;
  public int paintIndex=-1;
  public float[] preview;
  public float[][] fixtures;
  public string hdri;
  public float hdriYaw, hdriGain=1;
  public bool hdriBackground=true;
  public int beam;
  public string[] headlamps;
  public bool filmic=true;
  public float[] eye, target, pick;
  public bool wire, ground, shadows;
  public bool cull=true;
  // Defaults: full-resolution AO, no history, no occlusion queries.
  public bool halfAO, temporalAO, occlusionCull;
  public bool frustum=true, instancing=true;
  public int[] hidden;
  public Dictionary<int,float[]> pose;
  public Dictionary<string,float[]> lamps;
  public Change[] changes;
  public string[] textures, drop;
}
class Scene {
  public Material[] materials;
  public Mesh[] meshes;
  public Mesh[] nodes;
  public int[] bindings;
  public string[] textures, skipped;
  public int adjustments, ignored;
  public string studio, fallback;
}

// A local-space triangle BVH is shared by every pose of a mesh. Only the
// ray moves on animation. Never reorder the index buffer used for rendering.
sealed class PickTree {
  struct Node {
    public BoundingBox box;
    public int start,count,left,right;
  }
  readonly List<Node> nodes=new List<Node>();
  readonly int[] order;

  public PickTree(Mesh mesh) {
    order=new int[mesh.indices/3];
    var centers=new Vector3[order.Length];
    for(int i=0;i<order.Length;i++) {
      order[i]=i;
      centers[i]=(mesh.positions[mesh.faces[3*i]]+mesh.positions[mesh.faces[3*i+1]]+
                  mesh.positions[mesh.faces[3*i+2]])/3f;
    }
    Build(mesh,centers,0,order.Length,0);
  }
  static float Axis(Vector3 v,int axis) { return axis==0?v.X:axis==1?v.Y:v.Z; }
  int Build(Mesh mesh,Vector3[] centers,int start,int end,int depth) {
    int index=nodes.Count;
    nodes.Add(new Node());
    Vector3 lo=new Vector3(float.MaxValue),hi=new Vector3(float.MinValue);
    Vector3 minCenter=lo,maxCenter=hi;
    for(int i=start;i<end;i++) {
      int tri=order[i];
      minCenter=Vector3.Minimize(minCenter,centers[tri]);
      maxCenter=Vector3.Maximize(maxCenter,centers[tri]);
      for(int j=0;j<3;j++) {
        Vector3 p=mesh.positions[mesh.faces[tri*3+j]];
        lo=Vector3.Minimize(lo,p);
        hi=Vector3.Maximize(hi,p);
      }
    }
    var node=new Node{box=new BoundingBox(lo,hi),start=start,count=end-start};
    if(end-start>16 && depth<28) {
      Vector3 span=maxCenter-minCenter;
      int axis=span.X>=span.Y && span.X>=span.Z ? 0 : span.Y>=span.Z ? 1 : 2;
      float pivot=Axis(minCenter+maxCenter,axis)*.5f;
      int mid=start;
      for(int i=start;i<end;i++) if(Axis(centers[order[i]],axis)<pivot) {
        int old=order[mid]; order[mid++]=order[i]; order[i]=old;
      }
      if(mid>start && mid<end) {
        node.count=0;
        node.left=Build(mesh,centers,start,mid,depth+1);
        node.right=Build(mesh,centers,mid,end,depth+1);
      }
    }
    nodes[index]=node;
    return index;
  }
  public void Intersect(int index,Mesh mesh,Ray ray,bool cull,bool mirrored,ref float nearest,ref int tested) {
    var node=nodes[index];
    float distance;
    if(!Ray.Intersects(ray,node.box,out distance))return;
    if(node.count==0) {
      Intersect(node.left,mesh,ray,cull,mirrored,ref nearest,ref tested);
      Intersect(node.right,mesh,ray,cull,mirrored,ref nearest,ref tested);
    } else {
      for(int i=node.start;i<node.start+node.count;i++)
        Test(mesh,order[i]*3,ray,cull,mirrored,ref nearest,ref tested);
    }
  }
  public static void Test(Mesh mesh,int i,Ray ray,bool cull,bool mirrored,ref float nearest,ref int tested) {
    tested++;
    var a=mesh.positions[mesh.faces[i]];
    var b=mesh.positions[mesh.faces[i+1]];
    var c=mesh.positions[mesh.faces[i+2]];
    float dist;
    if(!Ray.Intersects(ray,a,b,c,out dist) || !(dist>0 && dist<nearest))return;
    if(cull) {
      float facing=Vector3.Dot(ray.Direction,Vector3.Cross(b-a,c-a));
      if(mirrored ? facing<=0 : facing>=0)return;
    }
    nearest=dist;
  }
}

class Mesh {
  public string name;
  public int vertices, indices, mat;
  public float[] world;
  public bool shadow, transparent, reuse;
  public int index;
  public Buffer vb, ib;
  public Matrix rest, transform;
  public Vector3[] positions;
  public PickTree pickTree;
  public ushort[] faces;
  public BoundingBox box;
  public Vector3 center;
  // World-space bounds of the transformed box (frustum/occlusion culling).
  public BoundingBox bounds;
  // FNV-1a over positions and indices: what the depth-only shadow pass reads.
  public ulong shape;
  public int duplicate=-1;
  // Results are valid only for a matching view and unchanged depth state.
  public bool occluded, pending;
  public Query query;
}

class Material {
  public float[] finish;
  public int source;
  public string shader;
  public string missingShader;
  public int blend, depth;
  public bool alphaTested;
  public bool masked, cutoutShader;
  public float cutoff;
  public Dictionary<string,string> slots;
  public Dictionary<string,JArray> props;
  public string[] locked;
  public Program program;
  public ShaderResourceView reflection;
  public List<Block> blocks = new List<Block>();
}
class Block {
  public int slot, emissive = -1;
  public Buffer buffer;
  public float[] data;
  public Dictionary<string,ShaderVariableDescription> vars;
  public void Put(string name, float a, float[] c) {
    ShaderVariableDescription v;
    if (!vars.TryGetValue(name,out v)) return;
    if (v.Size==4) data[v.StartOffset/4]=a;
    else if(c!=null) Array.Copy(c,0,data,v.StartOffset/4,Math.Min(v.Size/4,c.Length));
  }
}

class Program {
  public VertexShader vs;
  public PixelShader ps;
  public InputLayout layout;
  public Dictionary<int,string> textures = new Dictionary<int,string>();
  public Dictionary<int,Dictionary<string,ShaderVariableDescription>> vars =
    new Dictionary<int,Dictionary<string,ShaderVariableDescription>>();
  public Dictionary<int,int> sizes = new Dictionary<int,int>();
  public bool csp, usesCube, standardUV;
  public void InspectUV(ShaderBytecode code) {
    using(var r=new ShaderReflection(code)) {
      for(int i=0;i<r.Description.OutputParameters;++i) {
        var d=r.GetOutputParameterDescription(i);
        if(d.Register==3 && d.SemanticIndex==2 &&
           String.Equals(d.SemanticName,"TEXCOORD",StringComparison.OrdinalIgnoreCase)) standardUV=true;
      }
    }
  }
  public void Inspect(ShaderBytecode code) {
    using(var r=new ShaderReflection(code)) {
      var n=r.Description.BoundResources;
      for(int i=0;i<n;++i) {
        var desc=r.GetResourceBindingDescription(i);
        int k=desc.BindPoint;
        if(desc.Type==ShaderInputType.Texture) {
          textures[k]=desc.Name;
          if(desc.Name=="txCube") usesCube=true;
        }
        if(desc.Type!=ShaderInputType.ConstantBuffer || k<4) continue;
        var cb=r.GetConstantBuffer(desc.Name);
        var info=cb.Description;
        sizes[k]=sizes.ContainsKey(k)?Math.Max(sizes[k],info.Size):info.Size;
        if(!vars.ContainsKey(k)) vars[k]=new Dictionary<string,ShaderVariableDescription>(StringComparer.OrdinalIgnoreCase);
        for(int j=0;j<info.Variables;++j) {
          var v=cb.GetVariable(j).Description;
          vars[k][v.Name]=v;
        }
      }
    }
  }
}

sealed class NativeHost : IDisposable {
  readonly Device device=new Device(DriverType.Hardware);
  readonly DeviceContext ctx;
  readonly MemoryMappedViewAccessor output;
  readonly string dir;
  readonly Scene scene;
  readonly List<IDisposable> resources=new List<IDisposable>();
  readonly List<IDisposable> targets=new List<IDisposable>();
  readonly Dictionary<string,Program> programs=new Dictionary<string,Program>();
  readonly Dictionary<string,ShaderResourceView> images=new Dictionary<string,ShaderResourceView>(StringComparer.OrdinalIgnoreCase);
  readonly Dictionary<string,uint> constants=new Dictionary<string,uint>(StringComparer.OrdinalIgnoreCase);
  readonly List<Mesh> objects=new List<Mesh>();
  readonly List<string> badTextures=new List<string>();
  Dictionary<string,float[]> lamps=new Dictionary<string,float[]>();
  HashSet<int> hidden=new HashSet<int>();
  readonly Buffer cam,world,light,shadows,studio,cutout;
  readonly float[] cutoffData=new float[4];
  readonly RasterizerState solid, wire, front, frontWire, back, backWire, bias;
  readonly SamplerState anisotropic, trilinear;
  readonly BlendState blend,coverage,noColor;
  readonly DepthStencilState readOnly,noDepth,maskedColor;
  readonly ShaderResourceView white,normal,gray,black,cube,shadowView;
  readonly DepthStencilView shadowDepth;
  readonly RenderTargetView[] sides=new RenderTargetView[6];
  readonly PixelShader background,environment,filterCube,post,select,cutoutPS,maskedShadowPS;
  readonly PixelShader brightPass,downsample,combineBloom;
  readonly PixelShader resolveDepth,resolveDepthMS,occlusion,applyOcclusion;
  readonly PixelShader halfDepth,occlusionHalf,upsample,temporalPS,filterOcclusion,composeOcclusion;
  readonly VertexShader studioVS;
  readonly PixelShader paintPS,relightPS;
  readonly InputLayout studioLayout;
  readonly BlendState additive;
  readonly RasterizerState lightFront,lightSolid;
  readonly Buffer paint;
  readonly float[] paintData=new float[20];
  RenderTargetView linearTarget,occlusionTarget,halfDepthTarget,halfAOTarget,filteredTarget;
  ShaderResourceView depthView,linearView,occlusionView,halfDepthView,halfAOView,filteredView;
  // Temporal AO history, ping-pong: AO, signed depth, frame count.
  readonly RenderTargetView[] historyTargets=new RenderTargetView[2];
  readonly ShaderResourceView[] historyViews=new ShaderResourceView[2];
  int historyIndex,temporalFrame;
  bool historyValid,aoReset=true;
  string aoKey;
  Matrix lastVP;
  float lastFootprint;
  // Half through sixteenth resolution, then a quarter-size filtered composite.
  readonly RenderTargetView[] glowTargets=new RenderTargetView[5];
  readonly ShaderResourceView[] glowViews=new ShaderResourceView[5];
  readonly VertexShader fullscreen,shadowVS,selectVS,maskedShadowVS;
  readonly InputLayout position,positionUV;

  const int ShadowSize=2048;
  // Kunos applies up to six levels of reflection blur. Stop at 8x8 per
  // face so steep derivatives never reach the single-colour cube faces.
  const int CubeLevels=7;
  const int FilterSize=128;
  // Quarter mip increments, allocated only when used. Discard on lighting changes.
  readonly Dictionary<int,ShaderResourceView> filtered=new Dictionary<int,ShaderResourceView>();
  bool refreshProbes=true;
  Texture2D hdr, resolved, pixels, staging;
  DepthStencilView depth;
  RenderTargetView hdrTarget,target;
  ShaderResourceView hdrView;
  int width,height,msaa,msaaMode,lastLighting=-1;
  float lastReflections=-1;
  Vector3 lo=new Vector3(float.MaxValue),hi=new Vector3(float.MinValue);
  Vector3 eye,forward,right,up;
  Matrix vp,sun;
  // Camera + environment, direct lighting, then eight 3-vector studio lights.
  readonly float[] settings=new float[116+8*12+20];
  const int PrevVP=212, Temporal=228, HistoryFrames=16;
  readonly SamplerState panoramaSampler;
  ShaderResourceView panorama;
  string panoramaPath,lastPanorama;
  float[] skyLight;
  float lastYaw,lastGain;
  readonly float[] objectData=new float[16];
  // Camera visibility and depth-only instancing.
  const int InstanceBatch=64;
  readonly Buffer instances,boxVB,boxIB;
  readonly float[] instanceData=new float[InstanceBatch*16];
  readonly VertexShader instancedShadowVS;
  Matrix queryVP;
  bool queryValid,queryCull,queryFrustum;
  int queryPaint;
  float near;
  bool lastInstancing=true;
  int drawn,frustumCulled,occlusionTested,occlusionCulled;
  int shadowDraws,shadowInstances,instanceBatches;
  bool dirty=true, shadowEnabled;
  string hlsl,shaderCache,shaderKey;
  int cacheMisses;

  static string Hash(byte[] data) {
    using(var sha=System.Security.Cryptography.SHA256.Create())
      return BitConverter.ToString(sha.ComputeHash(data)).Replace("-","");
  }
  // Cache only editor-generated DXBC. A new source or profile cannot
  // accidentally reuse an earlier shader. The last 64 bytes check torn files.
  static ShaderBytecode CachedCode(string path) {
    if(!File.Exists(path))return null;
    try {
      byte[] raw=File.ReadAllBytes(path);
      if(raw.Length<96 || Encoding.ASCII.GetString(raw,0,4)!="DXBC")return null;
      string digest=Encoding.ASCII.GetString(raw,raw.Length-64,64);
      Array.Resize(ref raw,raw.Length-64);
      if(Hash(raw)!=digest)return null;
      using(var stream=new DataStream(raw,true,false))return new ShaderBytecode(stream);
    } catch(IOException) { return null; }
      catch(UnauthorizedAccessException) { return null; }
  }
  void SaveCode(string path,ShaderBytecode code) {
    string tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
    try {
      Directory.CreateDirectory(shaderCache);
      var data=code.Data;
      var raw=new byte[checked((int)data.Length)];
      Marshal.Copy(data.DataPointer,raw,0,raw.Length);
      using(var file=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write)) {
        file.Write(raw,0,raw.Length);
        file.Write(Encoding.ASCII.GetBytes(Hash(raw)),0,64);
      }
      if(File.Exists(path))File.Replace(tmp,path,null);
      else File.Move(tmp,path);
    } catch(IOException) { }
      catch(UnauthorizedAccessException) { }
    finally {
      try { File.Delete(tmp); } catch(IOException) { } catch(UnauthorizedAccessException) { }
    }
  }

  T Keep<T>(T value) where T:IDisposable { resources.Add(value); return value; }
  T Target<T>(T value) where T:IDisposable { targets.Add(value); return value; }
  static void Release(List<IDisposable> list) {
    for(int i=list.Count-1;i>=0;--i) list[i].Dispose();
    list.Clear();
  }
  static Vector3 Point(float[] a) { return new Vector3(a[0],a[1],a[2]); }
  static Matrix MatrixOf(float[] a) {
    var m=Matrix.Identity;
    for(int i=0;i<16;++i)m[i/4,i%4]=a[i];
    return m;
  }
  static void Write(float[] a,int i,Matrix m,bool transpose=true) {
    if(transpose) m=Matrix.Transpose(m);
    for(int j=0;j<16;++j)a[i+j]=m[j/4,j%4];
  }
  static void Write(float[] a,int i,Vector3 v,float w=1) {
    a[i]=v.X; a[i+1]=v.Y; a[i+2]=v.Z; a[i+3]=w;
  }
  Buffer Constant(int size) {
    return Keep(new Buffer(device,size,ResourceUsage.Dynamic,BindFlags.ConstantBuffer,CpuAccessFlags.Write,ResourceOptionFlags.None,0));
  }
  void Upload(Buffer dest,float[] values) {
    var box=ctx.MapSubresource(dest,MapMode.WriteDiscard,MapFlags.None);
    try { Marshal.Copy(values,0,box.Data.DataPointer,values.Length); }
    finally { ctx.UnmapSubresource(dest,0); }
  }
  void Bind(Buffer b,int slot) {
    ctx.VertexShader.SetConstantBuffer(b,slot);
    ctx.PixelShader.SetConstantBuffer(b,slot);
  }
  Buffer Data(byte[] bytes,BindFlags type) {
    using(var s=new DataStream(bytes,true,false))
      return Keep(new Buffer(device,s,bytes.Length,ResourceUsage.Immutable,type,CpuAccessFlags.None,ResourceOptionFlags.None,0));
  }

  [DllImport("d3dcompiler_47.dll",CallingConvention=CallingConvention.StdCall)]
  static extern int D3DCompile(byte[] source,UIntPtr size,string name,IntPtr defines,IntPtr include,
    string entry,string profile,uint flags,uint flags2,out IntPtr blob,out IntPtr error);
  ShaderBytecode Compile(string entry,string profile) {
    var path=Path.Combine(shaderCache,shaderKey+"-"+entry+"-"+profile+".dxbc");
    var cached=CachedCode(path);
    if(cached!=null)return cached;
    ++cacheMisses;
    byte[] bytes=Encoding.UTF8.GetBytes(hlsl);
    IntPtr result,error;
    int hr=D3DCompile(bytes,(UIntPtr)bytes.Length,"Studio.hlsl",IntPtr.Zero,IntPtr.Zero,
                      entry,profile,0,0,out result,out error);
    string why=entry;
    if(error!=IntPtr.Zero) {
      using(var msg=ShaderBytecode.FromPointer(error)) why=Marshal.PtrToStringAnsi(msg.Data.DataPointer);
    }
    if(hr<0) throw new InvalidDataException(why);
    var code=ShaderBytecode.FromPointer(result);
    SaveCode(path,code);
    return code;
  }
  PixelShader Pixel(string name) {
    using(var code=Compile(name,"ps_5_0")) return Keep(new PixelShader(device,code));
  }
  VertexShader Vertex(string name) {
    using(var code=Compile(name,"vs_5_0")) return Keep(new VertexShader(device,code));
  }
  static ShaderBytecode ReadCode(string path) {
    var bytes=File.ReadAllBytes(path);
    if(bytes.Length<32 || Encoding.ASCII.GetString(bytes,0,4)!="DXBC") throw new InvalidDataException("Invalid shader "+path);
    using(var s=new DataStream(bytes,true,false))return new ShaderBytecode(s);
  }

  Program Load(string shader) {
    Program p;
    if(programs.TryGetValue(shader,out p)) return p;
    p=new Program();
    p.csp=String.Equals(new DirectoryInfo(Path.GetDirectoryName(shader)).Name,"csp",StringComparison.OrdinalIgnoreCase);
    using(var vs=ReadCode(shader+"_vs.fxo"))
    using(var ps=ReadCode(shader+"_ps.fxo")) {
      p.Inspect(vs); p.Inspect(ps); p.InspectUV(vs);
      p.vs=Keep(new VertexShader(device,vs));
      p.ps=Keep(new PixelShader(device,ps));
      p.layout=Keep(new InputLayout(device,vs,new[]{
        new InputElement("POSITION",0,Format.R32G32B32_Float,0,0),
        new InputElement("NORMAL",0,Format.R32G32B32_Float,12,0),
        new InputElement("TEXCOORD",0,Format.R32G32_Float,24,0),
        new InputElement("TANGENT",0,Format.R32G32B32_Float,32,0)}));
    }
    programs[shader]=p;
    return p;
  }
  void Prepare(Material m) {
    Program p=m.program=Load(m.shader);
    m.slots=new Dictionary<string,string>(m.slots,StringComparer.OrdinalIgnoreCase);
    string shader=Path.GetFileName(m.shader);
    m.cutoutShader=shader.StartsWith("ksPerPixelAT",StringComparison.OrdinalIgnoreCase) ||
                   shader.StartsWith("ksPerPixelMultiMap_AT",StringComparison.OrdinalIgnoreCase);
    // D3D11 has no fixed-function alpha test. Several AT programs return
    // texture alpha but do not discard pixels or consume ksAlphaRef.
    m.masked=(m.alphaTested || m.cutoutShader || m.blend==2) && p.standardUV
             && m.slots.ContainsKey("txDiffuse") && !p.textures.ContainsKey(15) && !p.vars.ContainsKey(13);
    JArray value;
    m.cutoff=m.props.TryGetValue("ksAlphaRef",out value)?(float)value[0]:.5f;
    foreach(var item in p.vars) {
      int slot=item.Key;
      var b=new Block{slot=slot,buffer=Constant(p.sizes[slot]),data=new float[p.sizes[slot]/4],vars=item.Value};
      b.Put("ksAmbient",.5f,null); b.Put("ksDiffuse",.5f,null);
      b.Put("ksSpecularEXP",30,null); b.Put("sunSpecularEXP",300,null);
      b.Put("detailUVMultiplier",1,null); b.Put("shadowBiasMult",1,null);
      b.Put("normalMult",1,null); b.Put("diffuseMult",1,null);
      b.Put("fresnelEXP",5,null);
      foreach(var prop in m.props) {
        ShaderVariableDescription v;
        if(!b.vars.TryGetValue(prop.Key,out v)) continue;
        var a=prop.Value;
        int n=Math.Min(4,v.Size/4);
        b.Put(prop.Key,(float)a[0],n<2 ? null : a[n-1].ToObject<float[]>());
      }
      if(b.vars.ContainsKey("ksEmissive")) b.emissive=b.vars["ksEmissive"].StartOffset/4;
      Upload(b.buffer,b.data);
      m.blocks.Add(b);
    }
  }
  void Geometry(Mesh[] replacement=null) {
    if(replacement!=null) {
      foreach(var old in objects) {
        int i=old.index;
        if(i<replacement.Length && replacement[i]!=null && replacement[i].reuse) {
          // Metadata and transforms can change independently of vertex data.
          old.world=replacement[i].world;
          old.rest=old.transform=MatrixOf(old.world);
          replacement[i]=old;
          old.reuse=true;
        } else {
          resources.Remove(old.vb); resources.Remove(old.ib);
          old.vb.Dispose(); old.ib.Dispose();
          if(old.query!=null) { old.query.Dispose(); old.query=null; }
        }
      }
      objects.Clear();
      scene.meshes=replacement;
    }
    string path=Path.Combine(dir,replacement==null?"geometry.bin":"geometry.patch");
    using(var file=new BinaryReader(File.OpenRead(path))) {
      for(int i=0;i<scene.meshes.Length;++i) {
        var m=scene.meshes[i];
        if(m==null) continue;
        if(m.reuse) {
          if(m.vb==null || m.ib==null) throw new InvalidDataException("Missing mesh buffers");
          m.reuse=false;
          objects.Add(m);
          continue;
        }
        var vertices=file.ReadBytes(checked(m.vertices*44));
        var indices=file.ReadBytes(checked(m.indices*2));
        if(vertices.Length!=m.vertices*44 || indices.Length!=m.indices*2) throw new EndOfStreamException();
        m.index=i;
        m.vb=Data(vertices,BindFlags.VertexBuffer);
        m.ib=Data(indices,BindFlags.IndexBuffer);
        m.rest=m.transform=MatrixOf(m.world);
        m.positions=new Vector3[m.vertices]; m.faces=new ushort[m.indices];
        System.Buffer.BlockCopy(indices,0,m.faces,0,indices.Length);
        for(int j=0;j<m.vertices;++j) {
          int o=j*44;
          m.positions[j]=new Vector3(BitConverter.ToSingle(vertices,o),BitConverter.ToSingle(vertices,o+4),BitConverter.ToSingle(vertices,o+8));
        }
        m.box=BoundingBox.FromPoints(m.positions);
        if(m.indices>=288)m.pickTree=new PickTree(m);
        m.shape=Shape(m.positions,m.faces);
        m.occluded=m.pending=false;
        m.center=(m.box.Minimum+m.box.Maximum)*.5f;
        objects.Add(m);
      }
    }
    // Prove equality once per geometry edit. Visibility, transforms and
    // material masks can change every frame without changing this relation.
    var first=new Dictionary<ulong,Mesh>();
    foreach(var m in objects) {
      Mesh match;
      m.duplicate=-1;
      if(!first.TryGetValue(m.shape,out match))first.Add(m.shape,m);
      else if(SameShape(m,match))m.duplicate=match.duplicate=match.index;
    }
  }
  ShaderResourceView Color(byte r,byte g,byte b) {
    var desc=Description(1,1,Format.R8G8B8A8_UNorm,BindFlags.ShaderResource,1);
    using(var s=new DataStream(new byte[]{r,g,b,255},true,false))
    using(var tex=new Texture2D(device,desc,new DataRectangle(4,s)))
      return Keep(new ShaderResourceView(device,tex));
  }
  ShaderResourceView FlatNormal() {
    // UNORM8 cannot encode 0.5. Even 128 tilts a mirror finish at UV seams
    // where the tangent frame changes direction.
    var desc=Description(1,1,Format.R32G32B32A32_Float,BindFlags.ShaderResource,1);
    using(var s=new DataStream(new float[]{.5f,.5f,1f,1f},true,false))
    using(var tex=new Texture2D(device,desc,new DataRectangle(16,s)))
      return Keep(new ShaderResourceView(device,tex));
  }
  // Identify solid, uncompressed BGRA DDS swatches by contents, never by
  // filename. Real normal maps, mip chains and other formats pass through.
  static bool SolidDDS(byte[] data,out uint color) {
    color=0;
    if(data.Length<132 || data.Length>128+64*64*4 ||
       BitConverter.ToUInt32(data,0)!=0x20534444 || BitConverter.ToUInt32(data,4)!=124 ||
       BitConverter.ToUInt32(data,28)>1 || BitConverter.ToUInt32(data,76)!=32 ||
       (BitConverter.ToUInt32(data,80)&0x40)==0 || BitConverter.ToUInt32(data,84)!=0 ||
       BitConverter.ToUInt32(data,88)!=32 || BitConverter.ToUInt32(data,92)!=0xff0000 ||
       BitConverter.ToUInt32(data,96)!=0xff00 || BitConverter.ToUInt32(data,100)!=0xff) return false;
    uint h=BitConverter.ToUInt32(data,12), w=BitConverter.ToUInt32(data,16);
    if(h>64 || w>64 || w*h*4!=data.Length-128)return false;
    color=BitConverter.ToUInt32(data,128);
    for(int i=132;i<data.Length;i+=4) if(BitConverter.ToUInt32(data,i)!=color)return false;
    return true;
  }
  ShaderResourceView LoadImage(byte[] data) {
    var info=ImageLoadInformation.FromDefaults();
    bool dds=data.Length>=128 && BitConverter.ToUInt32(data,0)==0x20534444;
    int mips=dds?BitConverter.ToInt32(data,28):1;
    if(mips>1) return ShaderResourceView.FromMemory(device,data);
    // Avoid CPU mip generation by D3DX. Preserve BC data if supplied.
    info.MipLevels=1;
    using(var tex=Texture2D.FromMemory(device,data,info)) {
      var d=tex.Description;
      if(d.Width<8 || d.Height<8 || d.ArraySize!=1 ||
         (d.Format!=Format.R8G8B8A8_UNorm && d.Format!=Format.B8G8R8A8_UNorm))
        return new ShaderResourceView(device,tex);
      d.BindFlags=BindFlags.ShaderResource|BindFlags.RenderTarget;
      d.OptionFlags=ResourceOptionFlags.GenerateMipMaps;
      d.MipLevels=0;
      using(var targetTex=new Texture2D(device,d)) {
        ctx.CopySubresourceRegion(tex,0,targetTex,0,0,0,0);
        var srv=new ShaderResourceView(device,targetTex);
        ctx.GenerateMips(srv);
        return srv;
      }
    }
  }
  void Image(string name,string path) {
    ShaderResourceView old;
    if(images.TryGetValue(name,out old)) { old.Dispose(); images.Remove(name); }
    constants.Remove(name);
    try {
      byte[] data=File.ReadAllBytes(path);
      images[name]=LoadImage(data);
      uint color;
      if(SolidDDS(data,out color)) constants[name]=color;
      badTextures.Remove(name);
    }
    catch(Exception) { if(!badTextures.Contains(name)) badTextures.Add(name); }
  }
  ShaderResourceView Texture(Material m,string slot) {
    if(slot.StartsWith("txShadow")) return shadowView;
    if(slot=="txCube") return m.reflection ?? cube;
    string name;
    ShaderResourceView view;
    if(m.slots.TryGetValue(slot,out name) && images.TryGetValue(name,out view)) {
      uint color;
      if(slot=="txNormal" && constants.TryGetValue(name,out color) &&
         color==0xff8080ff && Scalar(m,"nmObjectSpace",0)==0) return normal;
      return view;
    }
    if(slot.Contains("Normal") || slot.Contains("NM")) return normal;
    if(slot.Contains("Detail") || slot=="txMaps") return gray;
    if(slot.Contains("Damage") || slot.Contains("Dust") || slot.Contains("Sticker") || slot=="txMask")return black;
    return white;
  }
  static Texture2DDescription Description(int w,int h,Format format,BindFlags flags,int samples) {
    return new Texture2DDescription {Width=w, Height=h, ArraySize=1, MipLevels=1, Format=format,
      SampleDescription=new Sample(samples,0), BindFlags=flags, Usage=ResourceUsage.Default};
  }
  RasterizerState Raster(FillMode fill,CullMode cull=CullMode.None,int offset=0) {
    return Keep(RasterizerState.FromDescription(device,new RasterizerStateDescription{
      FillMode=fill,CullMode=cull,IsFrontCounterclockwise=true,
      IsDepthClipEnabled=true,IsMultisampleEnabled=true,
      DepthBias=offset,SlopeScaledDepthBias=offset>0 ? 1.3f : 0}));
  }
  SamplerState Sampler(Filter filter,TextureAddressMode mode) {
    return Keep(SamplerState.FromDescription(device,new SamplerDescription {
      Filter=filter,AddressU=mode,AddressV=mode,AddressW=mode,MaximumAnisotropy=8,
      ComparisonFunction=Comparison.LessEqual,MaximumLod=float.MaxValue,BorderColor=new Color4(1f,1f,1f,1f)}));
  }
  BlendState Blend(bool alpha,bool color=true) {
    var desc=new BlendStateDescription{AlphaToCoverageEnable=color && !alpha};
    desc.RenderTargets[0]=new RenderTargetBlendDescription{
      BlendEnable=alpha,SourceBlend=BlendOption.SourceAlpha,DestinationBlend=BlendOption.InverseSourceAlpha,
      BlendOperation=BlendOperation.Add,SourceBlendAlpha=BlendOption.One,DestinationBlendAlpha=BlendOption.Zero,
      BlendOperationAlpha=BlendOperation.Add,RenderTargetWriteMask=color?ColorWriteMaskFlags.All:(ColorWriteMaskFlags)0};
    return Keep(BlendState.FromDescription(device,desc));
  }
  DepthStencilState Depth(bool test,Comparison comparison=Comparison.LessEqual) {
    return Keep(DepthStencilState.FromDescription(device,new DepthStencilStateDescription{
      IsDepthEnabled=test,DepthComparison=comparison,DepthWriteMask=DepthWriteMask.Zero}));
  }

  public NativeHost(string file,MemoryMappedViewAccessor output) {
    this.output=output;
    dir=Path.GetDirectoryName(file);
    scene=JsonConvert.DeserializeObject<Scene>(File.ReadAllText(file));
    ctx=device.ImmediateContext;
    hlsl=File.ReadAllText(scene.studio);
    shaderKey=Hash(Encoding.UTF8.GetBytes("D3DCompile47-v1-"+hlsl));
    shaderCache=Environment.GetEnvironmentVariable("ACSDK_SHADER_CACHE") ??
      Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"AC SDK","Shaders");
    fullscreen=Vertex("FullVS");
    shadowVS=Vertex("ShadowVS"); selectVS=Vertex("SelectVS");
    instancedShadowVS=Vertex("InstancedShadowVS");
    instances=Constant(instanceData.Length*sizeof(float));
    var corners=new float[24];
    for(int i=0;i<8;++i) { corners[3*i]=i&1; corners[3*i+1]=(i>>1)&1; corners[3*i+2]=(i>>2)&1; }
    var cubeBytes=new byte[corners.Length*4];
    System.Buffer.BlockCopy(corners,0,cubeBytes,0,cubeBytes.Length);
    boxVB=Data(cubeBytes,BindFlags.VertexBuffer);
    var faces=new ushort[]{0,1,3,0,3,2, 4,6,7,4,7,5, 0,4,5,0,5,1, 2,3,7,2,7,6, 0,2,6,0,6,4, 1,5,7,1,7,3};
    var faceBytes=new byte[faces.Length*2];
    System.Buffer.BlockCopy(faces,0,faceBytes,0,faceBytes.Length);
    boxIB=Data(faceBytes,BindFlags.IndexBuffer);
    using(var code=Compile("ShadowVS","vs_5_0"))
      position=Keep(new InputLayout(device,code,new[]{new InputElement("POSITION",0,Format.R32G32B32_Float,0,0)}));
    using(var code=Compile("MaskedShadowVS","vs_5_0")) {
      maskedShadowVS=Keep(new VertexShader(device,code));
      positionUV=Keep(new InputLayout(device,code,new[]{
        new InputElement("POSITION",0,Format.R32G32B32_Float,0,0),
        new InputElement("TEXCOORD",0,Format.R32G32_Float,24,0)}));
    }
    maskedShadowPS=Pixel("MaskedShadowPS");
    background=Pixel("BackdropPS"); environment=Pixel("CubePS"); post=Pixel("PostPS"); select=Pixel("SelectPS");
    filterCube=Pixel("FilterCubePS");
    brightPass=Pixel("BrightPS"); downsample=Pixel("DownPS"); combineBloom=Pixel("GlowPS");
    resolveDepth=Pixel("LinearPS"); resolveDepthMS=Pixel("LinearMSPS");
    occlusion=Pixel("OcclusionPS"); applyOcclusion=Pixel("ApplyOcclusionPS");
    halfDepth=Pixel("HalfDepthPS"); occlusionHalf=Pixel("OcclusionHalfPS"); upsample=Pixel("UpsamplePS");
    temporalPS=Pixel("TemporalPS"); filterOcclusion=Pixel("FilterOcclusionPS");
    composeOcclusion=Pixel("ComposeOcclusionMSPS");
    using(var code=Compile("StudioVS","vs_5_0")) {
      studioVS=Keep(new VertexShader(device,code));
      studioLayout=Keep(new InputLayout(device,code,new[]{
        new InputElement("POSITION",0,Format.R32G32B32_Float,0,0),
        new InputElement("NORMAL",0,Format.R32G32B32_Float,12,0),
        new InputElement("TEXCOORD",0,Format.R32G32_Float,24,0),
        new InputElement("TANGENT",0,Format.R32G32B32_Float,32,0)}));
    }
    paintPS=Pixel("PaintPS"); relightPS=Pixel("RelightPS");
    paint=Constant(paintData.Length*sizeof(float));
    var add=new BlendStateDescription();
    add.RenderTargets[0]=new RenderTargetBlendDescription {
      BlendEnable=true,SourceBlend=BlendOption.One,DestinationBlend=BlendOption.One,
      BlendOperation=BlendOperation.Add,SourceBlendAlpha=BlendOption.Zero,DestinationBlendAlpha=BlendOption.One,
      BlendOperationAlpha=BlendOperation.Add,RenderTargetWriteMask=ColorWriteMaskFlags.All};
    additive=Keep(BlendState.FromDescription(device,add));
    cam=Constant(224); world=Constant(64); light=Constant(160); shadows=Constant(208);
    studio=Constant(settings.Length*sizeof(float));
    solid=Raster(FillMode.Solid); wire=Raster(FillMode.Wireframe);
    front=Raster(FillMode.Solid,CullMode.Back); frontWire=Raster(FillMode.Wireframe,CullMode.Back);
    // The local-light vertex shader and the original game shader can differ
    // by a few depth ULPs. Bias only this additive, read-only second pass.
    lightFront=Raster(FillMode.Solid,CullMode.Back,-3);
    lightSolid=Raster(FillMode.Solid,CullMode.None,-3);
    back=Raster(FillMode.Solid,CullMode.Front); backWire=Raster(FillMode.Wireframe,CullMode.Front);
    bias=Raster(FillMode.Solid,offset:160);
    blend=Blend(true); coverage=Blend(false);
    noDepth=Depth(false); readOnly=Depth(true);
    cutoutPS=Pixel("CutoutPS");
    cutout=Constant(16);
    maskedColor=Depth(true,Comparison.Equal);
    noColor=Blend(false,false);
    white=Color(255,255,255); normal=FlatNormal(); gray=Color(128,128,128); black=Color(0,0,0);
    anisotropic=Sampler(Filter.Anisotropic,TextureAddressMode.Wrap);
    trilinear=Sampler(Filter.MinMagMipLinear,TextureAddressMode.Wrap);
    panoramaSampler=Keep(SamplerState.FromDescription(device,new SamplerDescription {
      Filter=Filter.MinMagMipLinear,AddressU=TextureAddressMode.Wrap,
      AddressV=TextureAddressMode.Clamp,AddressW=TextureAddressMode.Clamp,
      ComparisonFunction=Comparison.Never,MaximumAnisotropy=1,MaximumLod=float.MaxValue}));
    var clamp=Sampler(Filter.MinMagMipLinear,TextureAddressMode.Clamp);
    var cmp=Sampler(Filter.ComparisonMinMagLinearMipPoint,TextureAddressMode.Border);
    for(int i=0;i<16;++i) ctx.PixelShader.SetSampler(i==1?cmp:i==4?clamp:anisotropic,i);
    var sd=Description(ShadowSize,ShadowSize,Format.R32_Typeless,BindFlags.DepthStencil|BindFlags.ShaderResource,1);
    using(var image=new Texture2D(device,sd)) {
      shadowDepth=Keep(new DepthStencilView(device,image,new DepthStencilViewDescription {
        Dimension=DepthStencilViewDimension.Texture2D,Format=Format.D32_Float}));
      shadowView=Keep(new ShaderResourceView(device,image,new ShaderResourceViewDescription {
        Dimension=ShaderResourceViewDimension.Texture2D,Format=Format.R32_Float,MipLevels=1}));
    }
    var cd=Description(512,512,Format.R16G16B16A16_Float,BindFlags.ShaderResource|BindFlags.RenderTarget,1);
    cd.ArraySize=6; cd.MipLevels=CubeLevels;
    cd.OptionFlags=ResourceOptionFlags.TextureCube|ResourceOptionFlags.GenerateMipMaps;
    using(var tex=new Texture2D(device,cd)) {
      cube=Keep(new ShaderResourceView(device,tex,new ShaderResourceViewDescription{
        Dimension=ShaderResourceViewDimension.TextureCube,Format=cd.Format,MipLevels=CubeLevels}));
      for(int i=0;i<6;++i) sides[i]=Keep(new RenderTargetView(device,tex,new RenderTargetViewDescription {
        Dimension=RenderTargetViewDimension.Texture2DArray,ArraySize=1,FirstArraySlice=i,Format=cd.Format}));
    }
    Geometry();
    PrepareMaterials(scene);
    for(int i=0;i<scene.textures.Length;++i) Image(scene.textures[i],Path.Combine(dir,i+".image"));
    ctx.InputAssembler.PrimitiveTopology=Topology.TriangleList;
    Bind(cam,0); Bind(world,1); Bind(light,2); Bind(shadows,3);
  }

  void Resize(int w,int h,int mode) {
    if(width==w && height==h && msaaMode==mode) return;
    msaaMode=mode;
    queryValid=false;
    if(w<1 || h<1 || (long)w*h*4>output.Capacity) throw new InvalidDataException("Invalid frame dimensions");
    ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
    ctx.PixelShader.SetShaderResource(null,0);
    Release(targets);
    Array.Clear(glowTargets,0,glowTargets.Length);
    Array.Clear(glowViews,0,glowViews.Length);
    width=w; height=h;
    var format=Format.R16G16B16A16_Float;
    bool multisample=mode==4 || (mode==0 && w*h<=5000000);
    msaa=multisample && device.CheckMultisampleQualityLevels(format,4)>0 &&
      device.CheckMultisampleQualityLevels(Format.D32_Float,4)>0 ? 4 : 1;
    hdr=Target(new Texture2D(device,Description(w,h,format,BindFlags.RenderTarget|BindFlags.ShaderResource,msaa)));
    hdrTarget=Target(new RenderTargetView(device,hdr));
    resolved=msaa==1 ? hdr : Target(new Texture2D(device,Description(w,h,format,BindFlags.ShaderResource,1)));
    hdrView=Target(new ShaderResourceView(device,resolved));
    linearTarget=occlusionTarget=halfDepthTarget=halfAOTarget=filteredTarget=null;
    linearView=occlusionView=halfDepthView=halfAOView=filteredView=null;
    Array.Clear(historyTargets,0,2); Array.Clear(historyViews,0,2);
    historyValid=false;
    using(var z=new Texture2D(device,Description(w,h,Format.R32_Typeless,BindFlags.DepthStencil|BindFlags.ShaderResource,msaa))) {
      depth=Target(new DepthStencilView(device,z,new DepthStencilViewDescription {
        Dimension=msaa==1 ? DepthStencilViewDimension.Texture2D : DepthStencilViewDimension.Texture2DMultisampled,
        Format=Format.D32_Float}));
      depthView=Target(new ShaderResourceView(device,z,new ShaderResourceViewDescription {
        Dimension=msaa==1 ? ShaderResourceViewDimension.Texture2D : ShaderResourceViewDimension.Texture2DMultisampled,
        Format=Format.R32_Float,MipLevels=msaa==1?1:0}));
    }
    var desc=Description(w,h,Format.R8G8B8A8_UNorm,BindFlags.RenderTarget,1);
    pixels=Target(new Texture2D(device,desc));
    target=Target(new RenderTargetView(device,pixels));
    desc.Usage=ResourceUsage.Staging; desc.BindFlags=BindFlags.None; desc.CpuAccessFlags=CpuAccessFlags.Read;
    staging=Target(new Texture2D(device,desc));
  }

  void PrepareMaterials(Scene next) {
    var missing=new HashSet<string>(next.skipped);
    foreach(int index in objects.Select(m=>m.mat).Distinct()) {
      var mat=next.materials[index];
      if(mat.program!=null) {
        if(mat.missingShader!=null) missing.Add(mat.missingShader);
        continue;
      }
      // Unsupported signatures or unavailable bytecode affect one material only.
      if(mat.shader!=next.fallback) {
        try { Load(mat.shader); }
        catch(Exception ex) {
          if(!(ex is IOException || ex is SlimDXException || ex is ArgumentException))throw;
          mat.missingShader=Path.GetFileName(mat.shader);
          missing.Add(mat.missingShader);
          mat.shader=next.fallback;
        }
      }
      Prepare(mat);
    }
    next.skipped=missing.ToArray();
  }

  void Apply(Frame f) {
    if(f.update!=null || f.textures!=null) { refreshProbes=true; dirty=true; }
    if(f.update!=null || f.textures!=null || f.drop!=null || f.hidden!=null || f.pose!=null || f.changes!=null) {
      aoReset=true;
      queryValid=false;
    }
    if(f.update!=null) {
      if(f.update.meshes!=null) Geometry(f.update.meshes);
      // Reuse compiled shader pairs, geometry and textures on shader/slot edits.
      foreach(var mesh in objects) {
        int i=mesh.index;
        if(f.update.bindings!=null) mesh.mat=f.update.bindings[i];
        if(f.update.nodes!=null) {
          var node=f.update.nodes[i];
          mesh.name=node.name; mesh.shadow=node.shadow; mesh.transparent=node.transparent;
        }
      }
      var next=f.update.materials;
      for(int i=0;i<next.Length;++i)
        if(next[i]==null) next[i]=scene.materials[i];
      PrepareMaterials(f.update);
      for(int i=0;i<scene.materials.Length;++i) {
        var m=scene.materials[i];
        if(i<next.Length && m==next[i]) continue;
        foreach(var b in m.blocks) {
          resources.Remove(b.buffer);
          b.buffer.Dispose();
        }
      }
      scene.materials=f.update.materials;
      scene.skipped=f.update.skipped;
      scene.adjustments=f.update.adjustments;
      scene.ignored=f.update.ignored;
      dirty=true;
    }
    if(f.hidden!=null) { hidden=new HashSet<int>(f.hidden); dirty=true; }
    if(f.pose!=null) {
      foreach(var m in objects) {
        float[] pose;
        m.transform=f.pose.TryGetValue(m.index,out pose)?m.rest*MatrixOf(pose):m.rest;
      }
      dirty=true;
    }
    if(f.lamps!=null) lamps=f.lamps;
    if(f.changes!=null) foreach(var change in f.changes) foreach(var m in scene.materials) {
      if(m.source!=change.id || m.program==null)continue;
      if(m.locked.Contains(change.name)) continue;
      if(change.name=="ksDiffuse" || change.name=="ksSpecular")
        m.props[change.name]=new JArray(change.a);
      if(change.name=="ksSpecularEXP" || change.name=="isAdditive" ||
         change.name=="useDetail" || change.name=="nmObjectSpace") {
        m.props[change.name]=new JArray(change.a);
        refreshProbes=true;
      }
      if(change.name=="ksAlphaRef") { m.cutoff=change.a; dirty=true; }
      foreach(var b in m.blocks) {
        b.Put(change.name,change.a,change.c);
        Upload(b.buffer,b.data);
      }
    }
    if(f.textures!=null) for(int i=0;i<f.textures.Length;++i)
      Image(f.textures[i],Path.Combine(dir,i+".texture"));
    if(f.drop!=null) foreach(var name in f.drop) {
      ShaderResourceView view;
      if(images.TryGetValue(name,out view)) { view.Dispose(); images.Remove(name); }
      constants.Remove(name);
      badTextures.Remove(name);
    }
    if(dirty) {
      lo=new Vector3(float.MaxValue); hi=new Vector3(float.MinValue);
      foreach(var m in objects) {
        var a=new Vector3(float.MaxValue);
        var b=new Vector3(float.MinValue);
        foreach(var p in m.box.GetCorners()) {
          var v=Vector3.TransformCoordinate(p,m.transform);
          a=Vector3.Minimize(a,v); b=Vector3.Maximize(b,v);
        }
        m.bounds=new BoundingBox(a,b);
        if(!hidden.Contains(m.index)) { lo=Vector3.Minimize(lo,a); hi=Vector3.Maximize(hi,b); }
      }
      if(lo.X>hi.X) { lo=new Vector3(-1); hi=new Vector3(1); }
    }
  }

  void Projectors(Frame f,Vector3 mid,Vector3 extent) {
    Array.Clear(settings,68,16);
    if(!f.ground || f.beam==0 || f.headlamps==null || f.headlamps.Length==0)return;
    foreach(var m in objects) {
      float[] rgb;
      if(hidden.Contains(m.index) || !lamps.TryGetValue(m.name,out rgb) ||
         !f.headlamps.Contains(m.name))continue;
      var center=Vector3.TransformCoordinate(m.center,m.transform);
      // +Z is the nose. A LIGHT group may include tails or duplicate mesh names.
      if(center.Z<=mid.Z+.3f*extent.Z)continue;
      float peak=Math.Max(rgb[0],Math.Max(rgb[1],rgb[2]));
      if(peak<=0)continue;
      float minX=center.X,maxX=center.X;
      foreach(var p in m.box.GetCorners()) {
        float x=Vector3.TransformCoordinate(p,m.transform).X;
        minX=Math.Min(minX,x); maxX=Math.Max(maxX,x);
      }
      // Split a shared left/right mesh. Multiple LED strips on one side
      // represent one projector, so only use the brightest one.
      bool pair=minX<mid.X-.2f*extent.X && maxX>mid.X+.2f*extent.X;
      for(int side=0;side<2;++side) {
        if(!pair && side!=(center.X<mid.X?0:1))continue;
        int slot=68+side*8;
        if(settings[slot+7]>=peak)continue;
        var source=center;
        if(pair)source.X=mid.X+.8f*((side==0?minX:maxX)-mid.X);
        Write(settings,slot,source,f.beam);
        // Compress extreme channel ratios from emissive glass for the floor.
        var tint=Point(rgb)/peak;
        tint.X=(float)Math.Pow(tint.X,.32);
        tint.Y=(float)Math.Pow(tint.Y,.32);
        tint.Z=(float)Math.Pow(tint.Z,.32);
        Write(settings,slot+4,tint*(peak/(peak+5f)),peak);
      }
    }
  }

  // The worker has already decoded and bounded the image. Swap textures
  // only after a successful upload, so a failed load keeps the old scene.
  unsafe void LoadPanorama(string path) {
    if(path==null || path==panoramaPath)return;
    using(var file=File.OpenRead(path))
    using(var reader=new BinaryReader(file)) {
      int w=reader.ReadInt32(),h=reader.ReadInt32();
      if(w<1 || w>4096 || h<1 || h>2048 || file.Length!=40L+w*h*8)
        throw new InvalidDataException("Invalid HDRI buffer.");
      var info=new float[8];
      for(int i=0;i<8;i++)info[i]=reader.ReadSingle();
      var desc=Description(w,h,Format.R16G16B16A16_Float,BindFlags.ShaderResource,1);
      using(var map=MemoryMappedFile.CreateFromFile(file,null,0,MemoryMappedFileAccess.Read,
                                                   HandleInheritability.None,true))
      using(var view=map.CreateViewAccessor(0,0,MemoryMappedFileAccess.Read)) {
        byte* ptr=null;
        view.SafeMemoryMappedViewHandle.AcquirePointer(ref ptr);
        try {
          using(var data=new DataStream((IntPtr)(ptr+40),w*h*8,true,false))
          using(var tex=new Texture2D(device,desc,new DataRectangle(w*8,data))) {
            var next=new ShaderResourceView(device,tex);
            if(panorama!=null)panorama.Dispose();
            panorama=next;
            panoramaPath=path;
            skyLight=info;
          }
        } finally { view.SafeMemoryMappedViewHandle.ReleasePointer(); }
      }
    }
  }

  void Lighting(Frame f) {
    bool day=f.lighting==1, night=f.lighting==2;
    Vector3 sunDir=Vector3.Normalize(day ? new Vector3(.52f,.76f,.39f) :
         night ? new Vector3(-.72f,.81f,-.35f) : new Vector3(.38f,1,.28f));
    if(f.hdri!=null) {
      double az=skyLight[3]+f.hdriYaw*Math.PI/180, alt=skyLight[4];
      sunDir=new Vector3((float)(Math.Sin(az)*Math.Cos(alt)),(float)Math.Sin(alt),
                         (float)(Math.Cos(az)*Math.Cos(alt)));
    }
    Vector3 mid=(lo+hi)*.5f, extent=(hi-lo)*.5f;
    float radius=Math.Max(.05f,extent.Length());
    eye=Point(f.eye);
    forward=Vector3.Normalize(Point(f.target)-eye);
    var vertical=Math.Abs(forward.Y)>.999999f ? Vector3.UnitZ : Vector3.UnitY;
    right=Vector3.Normalize(Vector3.Cross(forward,vertical));
    up=Vector3.Cross(right,forward);
    Matrix view=Matrix.LookAtRH(eye,Point(f.target),up);
    float aspect=(float)width/height;
    float distance=(eye-mid).Length();
    near=Math.Max(.0005f,radius*.0008f);
    Matrix proj=Matrix.PerspectiveFovRH(f.fov,aspect,near,distance+radius*6+5);
    vp=view*proj;
    sun=Matrix.LookAtRH(mid+sunDir*radius*3,mid,Vector3.UnitY)
         * Matrix.OrthoRH(radius*2.35f,radius*2.35f,radius*.1f,radius*6);
    float[] c=new float[56];
    Write(c,0,view); Write(c,16,proj); Write(c,32,vp); Write(c,48,eye);
    c[52]=width; c[53]=height;
    Upload(cam,c);
    float[] l=new float[40];
    Write(l,0,sunDir,0);
    Write(l,4,(day?new Vector3(1.03f,1.14f,1.31f):night?new Vector3(.55f,.65f,.82f):new Vector3(1.09f,1.14f,1.23f))*f.fill);
    Write(l,8,day?new Vector3(1.9f,1.73f,1.48f):night?new Vector3(.94f,1.12f,1.39f):new Vector3(1.26f,1.22f,1.16f));
    if(f.hdri!=null) {
      // The material shaders take one directional light and ambient RGB.
      float energy=(skyLight[0]+skyLight[1]+skyLight[2])/3;
      for(int j=0;j<3;++j) {
        l[4+j]=Math.Min(16,skyLight[j]*1.65f*f.fill*f.hdriGain);
        l[8+j]=Math.Min(16,energy*(.95f+.75f*skyLight[5+j])*f.hdriGain);
      }
    }
    l[23]=100000; l[24]=0;
    for(int i=4;i<12;++i)l[i]*=1.48f;
    Upload(light,l);
    float[] s=new float[52];
    for(int i=0;i<3;++i)Write(s,16*i,sun);
    s[48]=s[49]=s[50]=.00045f; s[51]=1f/ShadowSize;
    Upload(shadows,s);
    float half=(float)Math.Tan(f.fov*.5);
    Write(settings,0,vp,false); Write(settings,16,sun,false);
    Write(settings,32,eye); Write(settings,36,forward);
    Write(settings,40,right*(aspect*half)); Write(settings,44,up*half);
    Write(settings,48,new Vector3(mid.X,lo.Y-.0003f*radius,mid.Z));
    Write(settings,52,extent);
    settings[56]=f.lighting; settings[58]=f.ground?1:0; settings[59]=f.shadows?1:0;
    settings[60]=1f/width; settings[61]=1f/height; settings[62]=f.exposure; settings[63]=ShadowSize;
    settings[64]=f.reflections; settings[65]=f.softness; settings[66]=f.filmic?1:0;
    settings[67]=f.bloom;
    settings[88]=f.hdriYaw/360f;
    settings[89]=f.hdri!=null?f.hdriGain:0;
    settings[90]=f.hdriBackground?1:0;
    settings[92]=f.ssao; settings[93]=f.contact;
    settings[94]=Math.Max(.02f,Math.Min(.5f,f.aoRadius));
    settings[95]=Math.Max(.02f,Math.Min(.5f,f.contactLength));
    // Positive camera distance z = projection.M43 / (depth + projection.M33).
    settings[96]=proj.M43; settings[97]=proj.M33;
    settings[98]=2*half/height; settings[99]=1/settings[98];
    settings[100]=Vector3.Dot(sunDir,right); settings[101]=Vector3.Dot(sunDir,up);
    settings[102]=Vector3.Dot(sunDir,forward);
    int count=0;
    if(f.fixtures!=null)foreach(var fixture in f.fixtures) {
      if(fixture==null || fixture.Length!=12)continue;
      Array.Copy(fixture,0,settings,116+12*count,12);
      if(++count==8)break;
    }
    Write(settings,104,sunDir,count);
    Array.Copy(l,4,settings,108,8);
    Projectors(f,mid,extent);
    Upload(studio,settings);
    Bind(studio,12);
  }

  void Viewport(int w,int h) { ctx.Rasterizer.SetViewports(new Viewport(0,0,w,h,0f,1f)); }
  void Screen(RenderTargetView dest,PixelShader shader,BlendState mode=null) {
    ctx.OutputMerger.SetTargets(dest);
    ctx.OutputMerger.DepthStencilState=noDepth;
    ctx.OutputMerger.BlendState=mode;
    ctx.Rasterizer.State=solid;
    ctx.InputAssembler.InputLayout=null;
    ctx.VertexShader.Set(fullscreen);
    ctx.PixelShader.Set(shader);
    ctx.Draw(3,0);
  }

  // Sample only the opaque depth buffer. Compositing here leaves transparent
  // glass, light inserts, selection and the later bloom pass intact.
  void ScreenTarget(int w,int h,Format format,out RenderTargetView rtv,out ShaderResourceView srv) {
    var d=Description(w,h,format,BindFlags.RenderTarget|BindFlags.ShaderResource,1);
    using(var tex=new Texture2D(device,d)) {
      rtv=Target(new RenderTargetView(device,tex));
      srv=Target(new ShaderResourceView(device,tex));
    }
  }
  void DropScreen(ref RenderTargetView targetView,ref ShaderResourceView textureView) {
    if(targetView==null)return;
    targets.Remove(targetView);
    targets.Remove(textureView);
    targetView.Dispose(); textureView.Dispose();
    targetView=null; textureView=null;
  }
  // Release optional buffers when the user turns an effect off. In
  // particular, both temporal textures together use 126.6 MiB at 4K.
  void ReleaseUnusedAO(Frame f,bool enabled) {
    if(!enabled) {
      DropScreen(ref linearTarget,ref linearView);
      DropScreen(ref occlusionTarget,ref occlusionView);
      DropScreen(ref filteredTarget,ref filteredView);
    }
    if(!enabled || !f.halfAO || f.ssao<=0) {
      DropScreen(ref halfDepthTarget,ref halfDepthView);
      DropScreen(ref halfAOTarget,ref halfAOView);
    }
    if(!enabled || !f.temporalAO)
      for(int i=0;i<2;++i)DropScreen(ref historyTargets[i],ref historyViews[i]);
  }
  // Pixel storage only, excluding driver alignment and resource headers.
  long AOBytes() {
    long pixels=(long)width*height;
    return pixels*((linearTarget!=null?5:0)+(filteredTarget!=null?1:0)+
                   (historyTargets[0]!=null?16:0))+
           (halfDepthTarget==null?0:12L*((width+1)/2)*((height+1)/2));
  }
  void Unbind(params int[] slots) {
    ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
    foreach(int slot in slots) ctx.PixelShader.SetShaderResource(null,slot);
  }
  // Which settings invalidate the AO history. Camera motion does not: the
  // temporal pass reprojects and rejects samples from other surfaces.
  string OcclusionKey(Frame f) {
    return String.Join(",",new object[]{f.ssao,f.contact,f.aoRadius,f.contactLength,f.halfAO,f.wire,
      f.ground,f.cull,f.shadows,f.lighting,width,height,msaa,f.frustum,f.occlusionCull,
      settings[104],settings[105],settings[106]});
  }
  void Occlude(Frame f) {
    int hw=(width+1)/2, hh=(height+1)/2;
    if(linearTarget==null) {
      ScreenTarget(width,height,Format.R32_Float,out linearTarget,out linearView);
      ScreenTarget(width,height,Format.R8_UNorm,out occlusionTarget,out occlusionView);
    }
    bool halfAO=f.halfAO && f.ssao>0;
    if(halfAO && halfDepthTarget==null) {
      ScreenTarget(hw,hh,Format.R32_Float,out halfDepthTarget,out halfDepthView);
      ScreenTarget(hw,hh,Format.R16G16B16A16_Float,out halfAOTarget,out halfAOView);
    }
    if(msaa>1 && filteredTarget==null)
      ScreenTarget(width,height,Format.R8_UNorm,out filteredTarget,out filteredView);
    // Use 8 bytes per pixel for history. On a reset present the original
    // R8 signal while seeding history, so frame one has no rounding error.
    if(f.temporalAO && historyTargets[0]==null)
      for(int i=0;i<2;++i) ScreenTarget(width,height,Format.R16G16B16A16_Float,out historyTargets[i],out historyViews[i]);
    string key=f.temporalAO?OcclusionKey(f):null;
    if(!f.temporalAO || aoReset || key!=aoKey) { historyValid=false; temporalFrame=0; }
    aoKey=key; aoReset=false;
    bool reuse=f.temporalAO && historyValid;
    Write(settings,PrevVP,lastVP,false);
    settings[Temporal]=reuse?1:0;
    // Rotate the sampling pattern each accumulated frame (golden ratio).
    settings[Temporal+1]=f.temporalAO?(float)((temporalFrame*0.6180339887498949)%1.0):0;
    settings[Temporal+2]=HistoryFrames;
    settings[Temporal+3]=lastFootprint;
    Upload(studio,settings);
    Bind(studio,12);
    Unbind();
    int slot=msaa==1?12:13;
    ctx.PixelShader.SetShaderResource(depthView,slot);
    Screen(linearTarget,msaa==1?resolveDepth:resolveDepthMS);
    Unbind(slot);
    if(halfAO) {
      Viewport(hw,hh);
      ctx.PixelShader.SetShaderResource(linearView,14);
      Screen(halfDepthTarget,halfDepth);
      Unbind(14);
      // Half-resolution constants: pixel size and metres per pixel double.
      float vx=settings[60],vy=settings[61],lz=settings[98],lw=settings[99];
      settings[60]=1f/hw; settings[61]=1f/hh; settings[98]=lz*2; settings[99]=lw*.5f;
      Upload(studio,settings);
      ctx.PixelShader.SetShaderResource(halfDepthView,14);
      Screen(halfAOTarget,occlusionHalf);
      Unbind(14);
      settings[60]=vx; settings[61]=vy; settings[98]=lz; settings[99]=lw;
      Upload(studio,settings);
      Viewport(width,height);
      ctx.PixelShader.SetShaderResource(linearView,14);
      ctx.PixelShader.SetShaderResource(halfDepthView,21);
      ctx.PixelShader.SetShaderResource(halfAOView,22);
      Screen(occlusionTarget,upsample);
      Unbind(21,22);
    } else {
      ctx.PixelShader.SetShaderResource(linearView,14);
      Screen(occlusionTarget,occlusion);
      Unbind();
    }
    var ao=occlusionView;
    if(f.temporalAO) {
      int next=historyIndex^1;
      ctx.PixelShader.SetShaderResource(occlusionView,16);
      ctx.PixelShader.SetShaderResource(reuse?historyViews[historyIndex]:null,20);
      Screen(historyTargets[next],temporalPS);
      Unbind(16,20);
      historyIndex=next; historyValid=true;
      if(reuse) ao=historyViews[next];
      temporalFrame++;
    }
    ctx.PixelShader.SetShaderResource(ao,16);
    if(msaa==1) Screen(hdrTarget,applyOcclusion,blend);
    else {
      Screen(filteredTarget,filterOcclusion);
      Unbind(16);
      ctx.PixelShader.SetShaderResource(filteredView,23);
      ctx.PixelShader.SetShaderResource(depthView,13);
      Screen(hdrTarget,composeOcclusion,blend);
      Unbind(13,23);
    }
    Unbind(14,16);
    lastVP=vp;
    lastFootprint=settings[98];
    ctx.OutputMerger.SetTargets(depth,hdrTarget);
  }
  void Bloom() {
    int w=width,h=height;
    for(int i=0;i<glowTargets.Length;++i) {
      bool combine=i==4;
      w=combine?(width+3)/4:(w+1)/2;
      h=combine?(height+3)/4:(h+1)/2;
      if(glowTargets[i]==null) {
        var desc=Description(w,h,Format.R16G16B16A16_Float,BindFlags.RenderTarget|BindFlags.ShaderResource,1);
        using(var tex=new Texture2D(device,desc)) {
          glowTargets[i]=Target(new RenderTargetView(device,tex));
          glowViews[i]=Target(new ShaderResourceView(device,tex));
        }
      }
      Viewport(w,h);
      settings[84]=1f/w; settings[85]=1f/h;
      Upload(studio,settings);
      if(combine) {
        for(int j=0;j<3;++j)ctx.PixelShader.SetShaderResource(glowViews[j+1],j);
      } else ctx.PixelShader.SetShaderResource(i==0?hdrView:glowViews[i-1],0);
      Screen(glowTargets[i],combine?combineBloom:i==0?brightPass:downsample);
      ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
    }
    ctx.PixelShader.SetShaderResource(null,2);
    ctx.PixelShader.SetShaderResource(glowViews[4],1);
    Viewport(width,height);
  }

  void DrawMesh(Mesh m) {
    Write(objectData,0,m.transform);
    Upload(world,objectData);
    ctx.InputAssembler.SetVertexBuffers(0,new VertexBufferBinding(m.vb,44,0));
    ctx.InputAssembler.SetIndexBuffer(m.ib,Format.R16_UInt,0);
    ctx.DrawIndexed(m.indices,0,0);
  }
  static float Scalar(Material m,string key,float fallback) {
    JArray a;
    return m.props.TryGetValue(key,out a)?(float)a[0]:fallback;
  }
  ShaderResourceView Reflection(Material m) {
    // Kunos SampleBias adds a triangle-dependent screen derivative to
    // material roughness. For constant gloss, supply a single filtered cube
    // to txCube alone. Never clamp the shared sampler used by 2D textures.
    string shader=Path.GetFileName(m.shader);
    float gloss=Scalar(m,"ksSpecularEXP",30);
    if(shader=="ksPerPixelMultiMap") {
      string name;
      uint color;
      if(Scalar(m,"useDetail",0)!=0 || !m.slots.TryGetValue("txMaps",out name) ||
         !constants.TryGetValue(name,out color))return cube;
      gloss*=((color>>8)&255)/255f;
      if(Scalar(m,"isAdditive",0)==2)gloss*=255f/8;
    } else if(shader!="ksPerPixelReflection")return cube;
    float lod=6*(1-Math.Max(0,Math.Min(255,gloss))/255);
    if(lod<3)return cube; // Preserve sharp and explicitly sampled reflections.
    int key=(int)Math.Round(lod*4);
    ShaderResourceView view;
    if(filtered.TryGetValue(key,out view))return view;
    var desc=Description(FilterSize,FilterSize,Format.R16G16B16A16_Float,
                         BindFlags.ShaderResource|BindFlags.RenderTarget,1);
    desc.ArraySize=6; desc.OptionFlags=ResourceOptionFlags.TextureCube;
    using(var tex=new Texture2D(device,desc)) {
      Viewport(FilterSize,FilterSize);
      ctx.PixelShader.SetShaderResource(cube,10);
      settings[55]=key*.25f; // bounds.w
      settings[60]=1f/FilterSize;
      for(int i=0;i<6;++i) {
        settings[57]=i;
        Upload(studio,settings);
        using(var face=new RenderTargetView(device,tex,new RenderTargetViewDescription {
          Dimension=RenderTargetViewDimension.Texture2DArray,ArraySize=1,FirstArraySlice=i,Format=desc.Format}))
          Screen(face,filterCube);
      }
      ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
      ctx.PixelShader.SetShaderResource(null,10);
      view=new ShaderResourceView(device,tex,new ShaderResourceViewDescription{
        Dimension=ShaderResourceViewDimension.TextureCube,Format=desc.Format,MipLevels=1});
      filtered.Add(key,view);
      return view;
    }
  }
  void ClearFiltered() {
    foreach(var view in filtered.Values)view.Dispose();
    filtered.Clear();
  }
  void Probes(Frame f) {
    bool moved=lastPanorama!=f.hdri || (f.hdri!=null && lastYaw!=f.hdriYaw);
    if(lastLighting!=f.lighting || lastReflections!=f.reflections || moved ||
       (f.hdri!=null && lastGain!=f.hdriGain)) {
      ctx.PixelShader.SetShaderResource(null,10);
      ClearFiltered();
      refreshProbes=true;
      Viewport(512,512);
      for(int i=0;i<6;++i) {
        settings[57]=i;
        Upload(studio,settings);
        Screen(sides[i],environment);
      }
      ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
      ctx.GenerateMips(cube);
      if(moved || lastLighting!=f.lighting)dirty=true;
      lastLighting=f.lighting;
      lastReflections=f.reflections;
      lastPanorama=f.hdri; lastYaw=f.hdriYaw; lastGain=f.hdriGain;
    }
    if(refreshProbes) {
      foreach(var m in scene.materials) if(m.program!=null && m.program.usesCube)
        m.reflection=Reflection(m);
      settings[55]=1;
      settings[60]=1f/width;
      Upload(studio,settings);
      refreshProbes=false;
    }
    if(!dirty && f.shadows==shadowEnabled && f.instancing==lastInstancing)return;
    for(int i=6;i<=8;++i)ctx.PixelShader.SetShaderResource(null,i);
    ctx.OutputMerger.SetTargets(shadowDepth,new RenderTargetView[0]);
    ctx.ClearDepthStencilView(shadowDepth,DepthStencilClearFlags.Depth,1,0);
    shadowDraws=shadowInstances=instanceBatches=0;
    if(f.shadows) {
      Viewport(ShadowSize,ShadowSize);
      ctx.OutputMerger.DepthStencilState=null;
      ctx.Rasterizer.State=bias;
      ctx.InputAssembler.InputLayout=position;
      ctx.VertexShader.Set(shadowVS);
      ctx.PixelShader.Set(null);
      bool masked=false;
      // Depth-only: the result is the per-texel minimum, independent of
      // draw order. Unmasked casters with identical geometry are batched.
      var groups=new Dictionary<int,List<Mesh>>();
      foreach(var m in objects) {
        if(!m.shadow || hidden.Contains(m.index))continue;
        var mat=scene.materials[m.mat];
        bool cut=mat.masked && mat.depth==0 && (mat.blend!=1 || mat.cutoutShader);
        if(!cut && mat.blend==1)continue;
        if(!cut && f.instancing && m.duplicate>=0) {
          List<Mesh> group;
          if(!groups.TryGetValue(m.duplicate,out group))groups[m.duplicate]=group=new List<Mesh>();
          group.Add(m);
          continue;
        }
        if(masked!=cut) {
          ctx.InputAssembler.InputLayout=cut?positionUV:position;
          ctx.VertexShader.Set(cut?maskedShadowVS:shadowVS);
          ctx.PixelShader.Set(cut?maskedShadowPS:null);
          masked=cut;
        }
        if(cut) {
          cutoffData[0]=Math.Max(1f/65535f,Math.Min(1f,mat.cutoff));
          Upload(cutout,cutoffData);
          ctx.PixelShader.SetConstantBuffer(cutout,13);
          ctx.PixelShader.SetShaderResource(Texture(mat,"txDiffuse"),15);
        }
        DrawMesh(m);
        ++shadowDraws;
      }
      ctx.InputAssembler.InputLayout=position;
      ctx.PixelShader.Set(null);
      foreach(var group in groups.Values) {
        if(group.Count==1) {
          ctx.VertexShader.Set(shadowVS);
          DrawMesh(group[0]);
          ++shadowDraws;
          continue;
        }
        // One vertex/index buffer, individual transforms by SV_InstanceID.
        var first=group[0];
        ctx.VertexShader.Set(instancedShadowVS);
        ctx.VertexShader.SetConstantBuffer(instances,4);
        ctx.InputAssembler.SetVertexBuffers(0,new VertexBufferBinding(first.vb,44,0));
        ctx.InputAssembler.SetIndexBuffer(first.ib,Format.R16_UInt,0);
        for(int start=0;start<group.Count;start+=InstanceBatch) {
          int n=Math.Min(InstanceBatch,group.Count-start);
          for(int i=0;i<n;++i) Write(instanceData,16*i,group[start+i].transform);
          Upload(instances,instanceData);
          ctx.DrawIndexedInstanced(first.indices,n,0,0,0);
          ++shadowDraws; ++instanceBatches;
        }
        shadowInstances+=group.Count;
      }
      ctx.PixelShader.SetShaderResource(null,15);
    }
    ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
    dirty=false;
    shadowEnabled=f.shadows;
    lastInstancing=f.instancing;
  }

  bool UseMask(Material mat) {
    return mat.masked && mat.depth==0 && (mat.blend!=2 || msaa==1);
  }

  void StudioSurface(Mesh m,Material mat,float[] layer) {
    bool finish=layer!=null;
    if(finish)Array.Copy(layer,paintData,16);
    paintData[16]=Scalar(mat,"ksSpecular",.1f);
    paintData[17]=Scalar(mat,"ksSpecularEXP",30);
    paintData[18]=Scalar(mat,"nmObjectSpace",0);
    paintData[19]=Scalar(mat,"ksDiffuse",.4f);
    Upload(paint,paintData);
    Bind(studio,12);
    Bind(paint,13);
    ctx.VertexShader.Set(studioVS);
    ctx.InputAssembler.InputLayout=studioLayout;
    ctx.PixelShader.SetShaderResource(Texture(mat,"txDiffuse"),17);
    ctx.PixelShader.SetShaderResource(Texture(mat,"txNormal"),18);
    ctx.PixelShader.SetSampler(anisotropic,0);
    if(finish) {
      ctx.PixelShader.SetShaderResource(cube,10);
      ctx.PixelShader.SetShaderResource(shadowView,6);
      ctx.PixelShader.SetShaderResource(Texture(mat,"txMaps"),19);
    }
    ctx.PixelShader.Set(finish?paintPS:relightPS);
    ctx.OutputMerger.BlendState=finish?null:additive;
    ctx.OutputMerger.DepthStencilState=finish?null:readOnly;
    DrawMesh(m);
  }

  void Surface(Mesh m,Frame f) {
    Material mat=scene.materials[m.mat];
    var p=mat.program;
    ctx.VertexShader.Set(p.vs);
    // Reflective shaders share s0 between the colour map and txCube.
    // Anisotropy amplifies differences in reflection gradients across edges.
    ctx.PixelShader.SetSampler(p.usesCube?trilinear:anisotropic,0);
    ctx.InputAssembler.InputLayout=p.layout;
    foreach(var item in p.textures) ctx.PixelShader.SetShaderResource(Texture(mat,item.Value),item.Key);
    float[] glow;
    bool lamp=lamps.TryGetValue(m.name,out glow) && !mat.locked.Contains("ksEmissive");
    foreach(var b in mat.blocks) {
      if(lamp && b.emissive>=0) {
        float[] copy=(float[])b.data.Clone();
        Array.Copy(glow,0,copy,b.emissive,3);
        Upload(b.buffer,copy);
      }
      Bind(b.buffer,b.slot);
    }
    bool mask=UseMask(mat);
    if(mask) {
      // Only surviving fragments may occlude the backing mesh. Reuse the
      // material VS for bit-identical depth, including animated transforms.
      cutoffData[0]=Math.Max(1f/65535f,Math.Min(1f,mat.cutoff));
      Upload(cutout,cutoffData);
      ctx.PixelShader.SetConstantBuffer(cutout,13);
      ctx.PixelShader.SetShaderResource(Texture(mat,"txDiffuse"),15);
      ctx.PixelShader.Set(cutoutPS);
      ctx.OutputMerger.BlendState=noColor;
      ctx.OutputMerger.DepthStencilState=null;
      DrawMesh(m);
    }
    ctx.PixelShader.Set(p.ps);
    // A cutout has already applied its alpha. Blending the surviving edge
    // again leaks the background colour when the backing draws later.
    bool translucent=mat.blend==1 && !(mask && mat.cutoutShader);
    ctx.OutputMerger.BlendState=translucent?blend:mat.blend==2 && !mask?coverage:null;
    ctx.OutputMerger.DepthStencilState=mask?maskedColor:mat.depth==1?readOnly:mat.depth==2?noDepth:null;
    if(!f.cull && mat.blend==1 && !mask) {
      // In two-sided inspection mode draw the far side of the glass first.
      // Otherwise the near triangles can block it in arbitrary index order.
      ctx.Rasterizer.State=f.wire?backWire:back;
      DrawMesh(m);
      ctx.Rasterizer.State=f.wire?frontWire:front;
      DrawMesh(m);
      ctx.Rasterizer.State=f.wire?wire:solid;
    } else DrawMesh(m);
    if(lamp)foreach(var b in mat.blocks) if(b.emissive>=0) Upload(b.buffer,b.data);
  }

  int pickTriangles;
  static unsafe uint Bits(float x) { return *(uint*)&x; }
  static ulong Shape(Vector3[] positions,ushort[] faces) {
    ulong h=14695981039346656037UL;
    foreach(var p in positions) {
      h=(h^Bits(p.X))*1099511628211UL;
      h=(h^Bits(p.Y))*1099511628211UL;
      h=(h^Bits(p.Z))*1099511628211UL;
    }
    foreach(var i in faces) h=(h^i)*1099511628211UL;
    return h^(ulong)positions.Length<<32^(ulong)faces.Length;
  }
  // Identical buffers as the shadow pass reads them: every position (the
  // only vertex attribute ShadowVS takes) and every index, bit for bit.
  static bool SameShape(Mesh a,Mesh b) {
    if(a==b) return true;
    if(a.shape!=b.shape || a.vertices!=b.vertices || a.indices!=b.indices ||
       a.positions.Length!=b.positions.Length || a.faces.Length!=b.faces.Length) return false;
    for(int i=0;i<a.faces.Length;++i) if(a.faces[i]!=b.faces[i]) return false;
    for(int i=0;i<a.positions.Length;++i) {
      Vector3 p=a.positions[i],q=b.positions[i];
      if(Bits(p.X)!=Bits(q.X) ||
         Bits(p.Y)!=Bits(q.Y) ||
         Bits(p.Z)!=Bits(q.Z)) return false;
    }
    return true;
  }

  // Conservative frustum test of the transformed bounds. Planes from the
  // row-vector view-projection: clip = p*vp, inside if -w<=x,y<=w, 0<=z<=w.
  readonly Vector4[] planes=new Vector4[6];
  void Frustum() {
    var m=vp;
    var c1=new Vector4(m.M11,m.M21,m.M31,m.M41);
    var c2=new Vector4(m.M12,m.M22,m.M32,m.M42);
    var c3=new Vector4(m.M13,m.M23,m.M33,m.M43);
    var c4=new Vector4(m.M14,m.M24,m.M34,m.M44);
    planes[0]=c4+c1; planes[1]=c4-c1; planes[2]=c4+c2; planes[3]=c4-c2; planes[4]=c3; planes[5]=c4-c3;
    for(int i=0;i<6;++i) {
      var p=planes[i];
      float l=(float)Math.Sqrt(p.X*p.X+p.Y*p.Y+p.Z*p.Z);
      planes[i]=l>0 ? p/l : p;
    }
  }
  bool InFrustum(Mesh m) {
    var b=m.bounds;
    // A margin against rounding of the bounds and the projection.
    float margin=1e-3f+1e-3f*(b.Maximum-b.Minimum).Length();
    foreach(var p in planes) {
      float x=p.X>=0?b.Maximum.X:b.Minimum.X, y=p.Y>=0?b.Maximum.Y:b.Minimum.Y, z=p.Z>=0?b.Maximum.Z:b.Minimum.Z;
      if(p.X*x+p.Y*y+p.Z*z+p.W < -margin) return false;
    }
    return true;
  }

  // Occlusion culling. Only materials that test depth can be hidden by it.
  bool Occludable(Mesh m) {
    return scene.materials[m.mat].depth!=2;
  }
  // A box that reaches the near plane is clipped and could report zero
  // samples while the mesh is visible: never test it, draw it.
  bool Testable(Mesh m) {
    var b=m.bounds;
    var padding=(b.Maximum-b.Minimum)*1e-3f+new Vector3(1e-4f);
    var a=b.Minimum-padding;
    var c=b.Maximum+padding;
    float w=(vp.M14>=0?a.X:c.X)*vp.M14+(vp.M24>=0?a.Y:c.Y)*vp.M24+
            (vp.M34>=0?a.Z:c.Z)*vp.M34+vp.M44;
    return w>=near*4;
  }
  void BoxState() {
    Bind(studio,12);
    ctx.OutputMerger.BlendState=noColor;
    ctx.OutputMerger.DepthStencilState=readOnly;
    ctx.Rasterizer.State=solid;
    ctx.InputAssembler.InputLayout=position;
    ctx.InputAssembler.SetVertexBuffers(0,new VertexBufferBinding(boxVB,12,0));
    ctx.InputAssembler.SetIndexBuffer(boxIB,Format.R16_UInt,0);
    ctx.VertexShader.Set(selectVS);
    ctx.PixelShader.Set(null);
  }
  void DrawBox(Mesh m,Query q) {
    var b=m.bounds;
    var size=b.Maximum-b.Minimum;
    var pad=size*1e-3f+new Vector3(1e-4f);
    Write(objectData,0,Matrix.Scaling(size+2*pad)*Matrix.Translation(b.Minimum-pad));
    Upload(world,objectData);
    ctx.Begin(q);
    ctx.DrawIndexed(36,0,0);
    ctx.End(q);
  }
  // The host reads the colour buffer back between requests. Read box
  // queries asynchronously on the next matching frame, never stall or
  // reorder draws. Any new camera, pose or depth state draws all candidates.
  bool ReuseVisibility(Frame f) {
    if(!queryValid || queryCull!=f.cull || queryFrustum!=f.frustum ||
       queryPaint!=f.paintIndex || f.preview!=null || f.lamps!=null)return false;
    for(int r=0;r<4;++r)for(int c=0;c<4;++c)
      if(queryVP[r,c]!=vp[r,c])return false;
    return true;
  }
  bool IsOccluded(Mesh m) {
    if(m.pending) {
      if(!ctx.IsDataAvailable(m.query,AsynchronousFlags.DoNotFlush))return false;
      m.occluded=ctx.GetData<long>(m.query,AsynchronousFlags.DoNotFlush)==0;
      m.pending=false;
    }
    return m.occluded;
  }
  void IssueHints(Frame f,List<Mesh> visible) {
    queryVP=vp; queryCull=f.cull; queryFrustum=f.frustum; queryPaint=f.paintIndex;
    queryValid=true;
    BoxState();
    foreach(var m in visible) {
      m.occluded=m.pending=false;
      if(!Occludable(m) || !Testable(m))continue;
      if(m.query==null)m.query=new Query(device,new QueryDescription(QueryType.Occlusion,QueryFlags.None));
      DrawBox(m,m.query);
      ++occlusionTested;
      m.pending=true;
    }
  }

  void Opaque(Mesh m,Frame f,List<Mesh> transparent) {
    Material mat=scene.materials[m.mat];
    bool preview=mat.source==f.paintIndex;
    float[] layer=preview?f.preview:mat.finish;
    if(!f.wire && layer!=null && layer.Length==16 && mat.locked.Length==0 &&
        (preview || (!m.transparent && mat.blend==0 && mat.depth==0 && !mat.masked))) {
      StudioSurface(m,mat,layer);
      return;
    }
    bool cutout=UseMask(mat) && (mat.cutoutShader || mat.blend!=1);
    if(!cutout && (m.transparent || mat.blend==1)) transparent.Add(m);
    else {
      Surface(m,f);
      if(!f.wire && settings[107]>0 && mat.depth==0 && !cutout) {
        ctx.Rasterizer.State=f.cull?lightFront:lightSolid;
        StudioSurface(m,mat,null);
        ctx.Rasterizer.State=f.cull?front:solid;
      }
    }
  }
  float[] Pick(Frame f,out int hit) {
    pickTriangles=0;
    hit=-1;
    if(f.pick==null) return null;
    float h=(float)Math.Tan(f.fov*.5);
    Vector3 d=Vector3.Normalize(forward+right*((f.pick[0]*2-1)*width/height*h)+up*((1-f.pick[1]*2)*h));
    float nearest=float.MaxValue;
    foreach(var m in objects) {
      if(hidden.Contains(m.index))continue;
      Matrix inv=Matrix.Invert(m.transform);
      var ray=new Ray(Vector3.TransformCoordinate(eye,inv),Vector3.TransformNormal(d,inv));
      float dist;
      if(!Ray.Intersects(ray,m.box,out dist))continue;
      bool mirrored=m.transform.Determinant()<0;
      float old=nearest;
      if(m.pickTree!=null)m.pickTree.Intersect(0,m,ray,f.cull,mirrored,ref nearest,ref pickTriangles);
      else for(int i=0;i+2<m.indices;i+=3)
        PickTree.Test(m,i,ray,f.cull,mirrored,ref nearest,ref pickTriangles);
      if(nearest<old)hit=m.index;
    }
    if(hit<0) return null;
    var pt=eye+nearest*d;
    return new[]{pt.X,pt.Y,pt.Z};
  }
  public object Draw(Frame f) {
    Resize(f.width,f.height,f.msaaMode);
    Apply(f);
    f.hdriYaw%=360;
    string hdriRequest=f.hdri,hdriError=null;
    try { LoadPanorama(f.hdri); }
    catch(Exception ex) {
      if(!(ex is IOException || ex is UnauthorizedAccessException || ex is SlimDXException ||
           ex is ArgumentException || ex is OutOfMemoryException))throw;
      hdriError=ex.Message;
      f.hdri=lastPanorama; f.hdriYaw=lastYaw; f.hdriGain=lastGain;
    }
    ctx.PixelShader.SetShaderResource(f.hdri==null?null:panorama,11);
    ctx.PixelShader.SetSampler(panoramaSampler,5);
    Lighting(f);
    Probes(f);
    Viewport(width,height);
    ctx.PixelShader.SetShaderResource(shadowView,6);
    Screen(hdrTarget,background);
    ctx.PixelShader.SetShaderResource(null,11);
    ctx.PixelShader.SetSampler(anisotropic,5);
    ctx.ClearDepthStencilView(depth,DepthStencilClearFlags.Depth,1,0);
    ctx.OutputMerger.SetTargets(depth,hdrTarget);
    ctx.Rasterizer.State=f.cull?(f.wire?frontWire:front):(f.wire?wire:solid);
    var transparent=new List<Mesh>();
    bool check=f.occlusionCull && !f.wire && f.preview==null;
    bool reuse=check && ReuseVisibility(f);
    if(!check)queryValid=false;
    var shown=check && !reuse ? new List<Mesh>() : null;
    drawn=frustumCulled=occlusionTested=occlusionCulled=0;
    if(f.frustum)Frustum();
    foreach(var m in objects) {
      if(hidden.Contains(m.index))continue;
      // Shadow maps keep every caster; only the camera pass is culled.
      if(f.frustum && !InFrustum(m)) { ++frustumCulled; continue; }
      if(reuse && IsOccluded(m)) { ++occlusionCulled; continue; }
      Opaque(m,f,transparent);
      ++drawn;
      if(shown!=null)shown.Add(m);
    }
    if(shown!=null) {
      IssueHints(f,shown);
      ctx.Rasterizer.State=f.cull?front:solid;
    }
    bool screenShadows=f.shadows && !f.wire && (f.ssao>0 || f.contact>0);
    ReleaseUnusedAO(f,screenShadows);
    if(screenShadows) {
      Occlude(f);
      ctx.Rasterizer.State=f.cull?front:solid;
    } else { historyValid=false; aoKey=null; }
    // A single mesh can span both lenses. Its centre can be nearer than
    // the outer glass even though every LED lies behind that depth writer.
    // Draw lit inserts before the shell, still testing against opaque parts.
    bool lightPass=(f.beam>0 || f.bloom>0) && f.headlamps!=null;
    foreach(var m in transparent.OrderByDescending(x=>lightPass &&
        lamps.ContainsKey(x.name) && f.headlamps.Contains(x.name))
        .ThenByDescending(x=>(Vector3.TransformCoordinate(x.center,x.transform)-eye).LengthSquared()))
      Surface(m,f);
    if(f.selected>=0 && f.selected<scene.meshes.Length && scene.meshes[f.selected]!=null && !hidden.Contains(f.selected)) {
      Bind(studio,12);
      ctx.InputAssembler.InputLayout=position;
      ctx.OutputMerger.BlendState=blend;
      ctx.OutputMerger.DepthStencilState=readOnly;
      ctx.Rasterizer.State=f.cull?frontWire:wire;
      ctx.VertexShader.Set(selectVS);
      ctx.PixelShader.Set(select);
      DrawMesh(scene.meshes[f.selected]);
    }
    ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
    if(msaa>1)ctx.ResolveSubresource(hdr,0,resolved,0,Format.R16G16B16A16_Float);
    Bind(studio,12);
    if(f.bloom>0)Bloom();
    ctx.PixelShader.SetShaderResource(hdrView,0);
    Screen(target,post);
    ctx.PixelShader.SetShaderResource(null,1);
    ctx.PixelShader.SetShaderResource(null,0);
    ctx.OutputMerger.SetTargets(new RenderTargetView[0]);
    Copy(f.page);
    int hit;
    float[] point=Pick(f,out hit);
    var active=scene.materials.Where(m=>m.program!=null).Select(m=>m.shader).Distinct().ToArray();
    return new {hit,point,cacheMisses,pickTriangles,hdriRequest,hdriError,samples=1,limit=1,shaders=active.Select(Path.GetFileName).ToArray(),
      csp=active.Count(k=>programs[k].csp),skipped=scene.skipped,adjustments=scene.adjustments,
      failedTextures=badTextures,ignored=scene.ignored,msaa,
      aoFrames=historyValid?Math.Min(temporalFrame,HistoryFrames):0,aoBytes=AOBytes(),
      stats=new {drawn,frustumCulled,occlusionTested,occlusionCulled,shadowDraws,shadowInstances,instanceBatches},
      cspMaterials=scene.materials.Where(m=>m.locked.Length>0).Select(m=>m.source).Distinct().ToArray()};
  }
  unsafe void Copy(int page) {
    // A one-page mapping remains valid for standalone render clients.
    long offset=page==1 ? output.Capacity/2 : 0;
    if(offset+(long)width*height*4>output.Capacity) throw new InvalidDataException("Invalid frame page");
    ctx.CopyResource(pixels,staging);
    var box=ctx.MapSubresource(staging,0,MapMode.Read,MapFlags.None);
    try {
      byte* dst=null;
      output.SafeMemoryMappedViewHandle.AcquirePointer(ref dst);
      try {
        dst+=offset;
        byte* src=(byte*)box.Data.DataPointer;
        int stride=4*width;
        if(box.RowPitch==stride)System.Buffer.MemoryCopy(src,dst,stride*height,stride*height);
        else for(int i=0;i<height;++i)System.Buffer.MemoryCopy(src+i*box.RowPitch,dst+i*stride,stride,stride);
      } finally {output.SafeMemoryMappedViewHandle.ReleasePointer();}
    } finally {ctx.UnmapSubresource(staging,0);}
  }
  public void Dispose() {
    ctx.ClearState();
    foreach(var mesh in objects)if(mesh.query!=null)mesh.query.Dispose();
    if(panorama!=null)panorama.Dispose();
    ClearFiltered();
    Release(targets);
    foreach(var image in images.Values)image.Dispose();
    Release(resources);
    device.Dispose();
  }

  static int Main(string[] args) {
    try {
      Console.InputEncoding=new UTF8Encoding(false);
      using(var map=MemoryMappedFile.OpenExisting(args[1],MemoryMappedFileRights.ReadWrite))
      using(var output=map.CreateViewAccessor())
      using(var host=new NativeHost(args[0],output)) {
        string line;
        while((line=Console.ReadLine())!=null) {
          var frame=JsonConvert.DeserializeObject<Frame>(line);
          Console.WriteLine(JsonConvert.SerializeObject(host.Draw(frame)));
          Console.Out.Flush();
        }
      }
      return 0;
    } catch(Exception e) {Console.Error.WriteLine(e);return 1;}
  }
}
