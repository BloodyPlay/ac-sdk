// Editor passes. Regular materials use their original AC/CSP shader pairs.
cbuffer Studio : register(b12) {
  row_major float4x4 vp;
  row_major float4x4 sunVP;
  float4 eye;
  float4 forward;
  float4 rightDir;
  float4 upDir;
  float4 origin;
  float4 bounds;
  float4 options; // lighting preset, cubemap face, ground, shadows
  float4 viewport; // inverse dimensions, exposure, shadow resolution
  float4 grade; // reflection strength, penumbra scale, filmic output, bloom gain
  float4 lampL, colorL, lampR, colorR; // world xyz + beam mode, tint + peak
  float4 glowSize; // inverse destination dimensions of current bloom pass
  float4 pano; // yaw in turns, linear exposure (0 for presets), show background
  float4 occlusion; // SSAO and contact strength, radius and ray length in metres
  float4 lens; // depth coefficients, metres per pixel at z=1, focal length in pixels
  float4 sunView; // toward the directional light, positive Z into the scene
  float4 keyLight; // direction, number of studio fixtures
  float4 ambient, sunlight;
  float4 fixtures[24]; // position/range, radiance/radius, direction/cone
}
cbuffer Object : register(b1) { float4x4 world; }
Texture2D depthTex : register(t6);
Texture2D hdr : register(t0);
Texture2D glow : register(t1);
Texture2D wideGlow : register(t2);
SamplerState linearClamp : register(s4);
SamplerComparisonState cmp : register(s1);

// Standard AC car shaders pass the base UV in TEXCOORD2, register 3.xy.
// Keep the full input prefix so the original vertex shader can be reused.
cbuffer Cutout : register(b13) { float cutoff; }
Texture2D maskTexture : register(t15);
SamplerState maskSampler : register(s0);
float4 CutoutPS(float4 pos:SV_Position, float3 a:TEXCOORD0,
                float3 b:TEXCOORD1, float2 uv:TEXCOORD2):SV_Target {
  clip(maskTexture.Sample(maskSampler,uv).a - cutoff);
  return 0;
}

float4 FullVS(uint index:SV_VertexID):SV_Position {
  return float4(index == 1 ? 3 : -1, index == 2 ? 3 : -1, 0, 1);
}
float4 ShadowVS(float3 p:POSITION):SV_Position {
  return mul(mul(float4(p,1), world),sunVP);
}
struct MaskedShadow { float4 position:SV_Position; float2 uv:TEXCOORD0; };
MaskedShadow MaskedShadowVS(float3 p:POSITION,float2 uv:TEXCOORD0) {
  MaskedShadow output;
  output.position=ShadowVS(p);
  output.uv=uv;
  return output;
}
void MaskedShadowPS(MaskedShadow input) {
  clip(maskTexture.Sample(maskSampler,input.uv).a - cutoff);
}
float4 SelectVS(float3 p:POSITION):SV_Position {
  return mul(mul(float4(p,1), world),vp);
}
float4 SelectPS():SV_Target { return float4(1,.32,.045,.58); }

float box(float2 p, float2 size, float blur) {
  float2 q = abs(p)-size;
  return 1-smoothstep(-blur,blur,max(q.x,q.y));
}
float3 sky(float3 d) {
  float3 sun = normalize(float3(.52,.76,.39));
  float sunCos=saturate(dot(d,sun));
  float horizon = exp(-abs(d.y)*8);
  float3 air = lerp(float3(.94,1.08,1.19),float3(.2,.41,.72),pow(saturate(d.y),.58));
  float halo=pow(sunCos,9)*.58+pow(sunCos,90)*3.1+pow(sunCos,900)*14;
  return air + float3(1,.91,.79)*(horizon*.33+halo);
}
float3 lighting(float3 d) {
  if(options.x == 1) {
    float3 ground=lerp(float3(.39,.36,.33),float3(.13,.135,.14),saturate(-d.y*2));
    float3 daylight=sky(d);
    // Broad sky variation above the horizon, continuous around the cube.
    float3 bank=normalize(float3(-.69,.32,.6));
    daylight+=float3(1,.975,.94)*pow(saturate(dot(d,bank)),12)*1.25;
    return lerp(ground,daylight,smoothstep(-.065,.08,d.y));
  }
  float night = options.x == 2;
  float3 base = lerp(float3(.29,.33,.38), float3(.049,.063,.098),night);
  float3 col = base*(.26+.78*smoothstep(-.4,.85,d.y));
  // Long overhead diffusers and two banks of vertical light panels.
  if(d.y>0) {
    float2 v=d.xz/d.y;
    float3 key=lerp(float3(1,.965,.92),float3(.68,.81,1),night);
    col+=key*box(float2(abs(v.x)-.85,v.y),float2(.23,1.75),.13)*(d.x<0?2.45:1.75);
    col+=float3(.84,.91,1)*box(v,float2(.29,1.55),.18)*lerp(1.05,.44,night);
  }
  float2 side=d.zy/max(.01,abs(d.x));
  float2 end=d.xy/max(.01,abs(d.z));
  float3 warm = d.x>0 ? float3(1,.9,.76) : float3(.72,.86,1);
  col+=warm*box(side-float2(.04,.21),float2(1.7,.073),.047)*1.42;
  col+=warm*box(float2(abs(side.x)-.8,side.y-.38),float2(.08,.48),.065)*.96;
  col+=float3(.83,.9,1)*box(end-float2(.0,.45),float2(.91,.18),.105)*1.54;
  float rim=pow(saturate(dot(d,normalize(float3(-.37,.28,-1)))),12);
  col+=lerp(float3(.46,.51,.63),float3(.33,.56,1.04),night)*rim;
  return lerp(base*.77,col,smoothstep(-.36,-.045,d.y));
}
float3 cubeDirection(float2 a) {
  int i=(int)options.y;
  float3 d=i==0 ? float3(1,-a.y,-a.x) : i==1 ? float3(-1,-a.y,a.x)
          :i==2 ? float3(a.x,1,a.y) : i==3 ? float3(a.x,-1,-a.y)
          :i==4 ? float3(a.x,-a.y,1) : float3(-a.x,-a.y,-1);
  return normalize(d);
}
Texture2D panorama : register(t11);
SamplerState wrapLongitude : register(s5);
float3 environmentRGB(float3 d) {
  float u=(dot(d.xz,d.xz)>1e-12 ? atan2(d.x,d.z) : 0.)*.15915494309+.5-pano.x;
  float v=acos(clamp(d.y,-1.,1.))*.31830988618;
  return panorama.SampleLevel(wrapLongitude,float2(u,v),0).rgb*pano.y;
}
float4 CubePS(float4 p:SV_Position):SV_Target {
  float2 a=p.xy/256.-1;
  if(pano.y>0) {
    float3 c=0;
    [unroll] for(int y=-1;y<=1;y+=2)
      [unroll] for(int x=-1;x<=1;x+=2)
        c+=environmentRGB(cubeDirection(a+float2(x,y)/1024.));
    return float4(min(c*(.25*grade.x),65504.),1);
  }
  return float4(lighting(cubeDirection(a))*grade.x,1);
}

// Blur in direction space, including across cube edges. Keeping this at
// 128px avoids the visible bilinear grid of the 8px and 16px source mips.
TextureCube studioCube : register(t10);
float4 FilterCubePS(float4 p:SV_Position):SV_Target {
  float3 d=cubeDirection(p.xy*viewport.x*2-1);
  float lod=bounds.w;
  float stepSize=exp2(lod-1.5)/256.;
  float3 ref=abs(d.y)<.98 ? float3(0,1,0) : float3(0,0,1);
  float3 t=normalize(cross(ref,d)), b=cross(d,t);
  float3 sum=0;
  [unroll] for(int j=-2;j<=2;j++) {
    [unroll] for(int i=-2;i<=2;i++) {
      float weight=exp(-.5*(i*i+j*j));
      sum+=studioCube.SampleLevel(linearClamp,d+(t*i+b*j)*stepSize,lod-1.5).rgb*weight;
    }
  }
  return float4(sum/6.168924,1);
}
float shadow(float3 p) {
  float3 z=mul(float4(p,1),sunVP).xyz;
  float2 uv=z.xy*float2(.5,-.5)+.5;
  if(any(abs(z.xy)>.98) || z.z>1 || z.z<0) return 1;
  float s=0;
  // Contact stays crisp at the wheels. A raised caster casts a softer shadow.
  float blockers=0, gap=0;
  [unroll] for(int k=0;k<8;++k) {
    float angle=k*2.399963;
    float2 search=float2(cos(angle),sin(angle))*sqrt(k+.5)*4./viewport.w;
    float zDiff=z.z-depthTex.SampleLevel(linearClamp,uv+search,0).r-.0005;
    if(zDiff>0) { blockers+=1; gap+=zDiff; }
  }
  float spread=saturate(22*gap/max(blockers,1));
  float radius=lerp(1.4,options.x==1?6.:25.,spread)*grade.y;
  [unroll] for(int i=0;i<24;++i) {
    float a=2.399963*i;
    float2 delta=float2(cos(a),sin(a))*sqrt((i+.5)/24.)*radius/viewport.w;
    s+=depthTex.SampleCmpLevelZero(cmp,uv+delta,z.z-.0005);
  }
  return s/24.;
}
// Extra studio lights are local to the editor. Spot cones use a soft edge.
// Finite emitter width softens both the inverse-square falloff and gloss.
float3 directLighting(float3 pos,float3 n,float3 v,float3 base,float3 spec,float exponent) {
  float3 sum=0;
  [loop] for(int i=0;i<int(keyLight.w);i++) {
    float4 source=fixtures[3*i], energy=fixtures[3*i+1], cone=fixtures[3*i+2];
    float3 delta=source.xyz-pos;
    float d2=max(dot(delta,delta),.00001);
    float3 l=delta*rsqrt(d2);
    float fade=saturate(1.-d2/(source.w*source.w));
    float width=energy.w*energy.w;
    float intensity=fade*fade/max(.01,d2+width);
    if(cone.w>-.99) intensity*=smoothstep(cone.w,lerp(cone.w,1.,.44),dot(-l,cone.xyz));
    float ndl=saturate(dot(n,l));
    float power=max(1.,exponent/(1.+exponent*width/(4.*d2)));
    float3 h=v+l;
    float glint=pow(saturate(dot(h,n)*rsqrt(max(1.e-7,dot(h,h)))),power);
    sum+=energy.rgb*intensity*ndl*(base+spec*glint);
  }
  return sum;
}

cbuffer FinishData : register(b13) {
  float4 solidColour; // RGB, solid preview enabled
  float4 finishMix; // metallic, roughness, pearl amount, flake strength
  float4 pearlFlake; // pearl pigment RGB, flake scale in mm
  float4 varnish; // intercoat, intercoat roughness, clearcoat, use artwork
  float4 response; // Kunos specular, gloss, object-space normals, diffuse
}
Texture2D pigment : register(t17);
Texture2D microNormal : register(t18);
Texture2D paintMaps : register(t19);
struct StudioVertex {
  float4 position:SV_Position;
  float3 pos:POSITION0;
  float3 n:NORMAL0;
  float3 tangent:TANGENT0;
  float2 uv:TEXCOORD0;
  float3 local:TEXCOORD1;
};
float3 unitVector(float3 x) {
  return x*rsqrt(max(dot(x,x),1.e-14));
}
StudioVertex StudioVS(float3 pos:POSITION,float3 n:NORMAL,float2 uv:TEXCOORD0,float3 tangent:TANGENT) {
  StudioVertex o;
  float4 p=mul(float4(pos,1.),world);
  o.pos=p.xyz;
  o.position=mul(p,vp);
  float3 a=world[0].xyz,b=world[1].xyz,c=world[2].xyz;
  float3x3 invT=float3x3(cross(b,c),cross(c,a),cross(a,b));
  o.n=unitVector(mul(n,invT))*sign(dot(a,cross(b,c)));
  o.tangent=unitVector(mul(tangent,(float3x3)world));
  o.uv=uv;
  o.local=pos*float3(length(a),length(b),length(c));
  return o;
}
float3 finishNormal(StudioVertex s) {
  float3 n=unitVector(s.n);
  float3 t=unitVector(s.tangent-n*dot(s.tangent,n));
  float3 nm=microNormal.Sample(maskSampler,s.uv).xyz*2.-1.;
  if(response.z>.5)return unitVector(mul(nm,(float3x3)world));
  return unitVector(n*max(.02,nm.z)+t*nm.x+cross(n,t)*nm.y);
}
float4 RelightPS(StudioVertex s):SV_Target {
  float3 base=pigment.Sample(maskSampler,s.uv).rgb;
  return float4(directLighting(s.pos,finishNormal(s),unitVector(eye.xyz-s.pos),
               base*saturate(response.w),max(.04,response.x).xxx,clamp(response.y,2.,512.)),0);
}
float3 scatterHash(float3 p) {
  p=frac(p*float3(.1031,.1030,.0973));
  p+=dot(p,p.yxz+33.33);
  return frac((p.xxy+p.yxx)*p.zyx);
}
float3 environmentReflection(float3 dir,float rough) {
  return studioCube.SampleLevel(linearClamp,dir,rough*5.7).rgb;
}
float4 PaintPS(StudioVertex s):SV_Target {
  float3 base=pigment.Sample(maskSampler,s.uv).rgb;
  if(solidColour.w>.5)base=solidColour.rgb;
  float3 maps=paintMaps.Sample(maskSampler,s.uv).rgb;
  float3 n=finishNormal(s), v=unitVector(eye.xyz-s.pos), l=keyLight.xyz;
  float3 h=unitVector(l+v), r=reflect(-v,n);
  float grazing=1.-saturate(dot(n,v));
  float fresnel=pow(grazing,5.);
  float ndh=saturate(dot(n,h)), ndl=saturate(dot(n,l));
  float visibility=options.w>0?lerp(.14,1.,shadow(s.pos+n*.001)):1.;
  float metal=finishMix.x,rough=finishMix.y;
  float3 colour=lerp(base,pearlFlake.rgb,finishMix.z*smoothstep(.04,.90,grazing));
  float3 spec=lerp(1.,colour,metal*.85);
  float3 diffuse=colour*(.34-.18*metal);
  float3 output=diffuse*(ambient.xyz*(.72+.25*n.y)+sunlight.xyz*ndl*visibility);
  float3 reflection=environmentReflection(r,rough);
  output+=reflection*spec*lerp(.04,.54,metal)*(.73+.27*maps.b);
  output+=sunlight.rgb*spec*pow(ndh,lerp(225.,6.,rough))*ndl*visibility*(.07+.35*metal)*maps.r;

  // Flake normals are anchored in object space. Average unresolved specks
  // instead of letting single-pixel glints flicker when the camera moves.
  float3 cell=s.local*(1000./max(.1,pearlFlake.w));
  float3 seed=scatterHash(floor(cell));
  float3 grainNormal=unitVector(n+(seed-.5)*.84);
  float3 grain=environmentReflection(reflect(-v,grainNormal),.04);
  float sparkle=pow(saturate(dot(grainNormal,h)),260.)*visibility;
  float coverage=1.-smoothstep(.65,3.8,max(length(ddx(cell)),length(ddy(cell))));
  float3 flecks=lerp(reflection*.055,(grain*.52+sunlight.rgb*sparkle*2.)*pow(seed.z,5.),coverage);
  output+=finishMix.w*flecks*lerp(colour,1.,.45);

  // A broad tinted intermediate coat beneath a sharp dielectric clearcoat.
  float mid=varnish.x*(.085+.43*fresnel);
  float top=varnish.z*(.14+.72*fresnel);
  output=lerp(output,environmentReflection(r,varnish.y)*lerp(colour,1.,.83),mid);
  output=lerp(output,environmentReflection(r,.035),top);
  float peak=varnish.x*.22*pow(ndh,lerp(510.,18.,varnish.y))+varnish.z*1.6*pow(ndh,1000.);
  output+=peak*sunlight.rgb*ndl*visibility;
  output+=directLighting(s.pos,n,v,diffuse,spec*(.26+metal*.55),lerp(175.,8.,rough));
  output+=directLighting(s.pos,n,v,0.,lerp(.22,.96,fresnel).xxx*varnish.z,900.);
  return float4(min(output,65504.),1.);
}
// A floor-only approximation. The wider dipped pattern fades earlier,
// while the main beam adds a narrow core that reaches beyond it.
float3 projector(float3 pos,float4 source,float3 tint) {
  float z=pos.z-source.z;
  if(source.w==0 || z<=0)return 0;
  float height=clamp(source.y-pos.y,.25,1.5);
  float x=pos.x-source.x;
  float entry=smoothstep(.35,2.4,z/height);
  float spread=.23+.30*z;
  float low=exp(-x*x/(spread*spread))*(1-smoothstep(5.,14.,z/height));
  float core=.19+.13*z;
  float high=exp(-x*x/(core*core))*(1-smoothstep(12.,32.,z/height));
  float flux=.58*low/(1+.08*z*z);
  if(source.w>1)flux+=.88*high/(1+.04*z*z);
  return tint*entry*flux;
}
float4 BackdropPS(float4 p:SV_Position):SV_Target {
  float2 a=p.xy*viewport.xy*float2(2,-2)+float2(-1,1);
  float3 d=normalize(forward.xyz+rightDir.xyz*a.x+upDir.xyz*a.y);
  float day=options.x==1, night=options.x==2;
  float3 tint=lerp(float3(.946,.958,.984),float3(.49,.63,.94),night);
  float3 bg=day ? sky(d) : tint*lerp(.72,.128,night)*(.48+.65*exp(-abs(d.y)*3.2));
  bool showPanorama=pano.y>0 && pano.z>0;
  if(showPanorama)bg=environmentRGB(d);
  float t=(origin.y-eye.y)/d.y;
  if(options.z>0 && d.y<-.00001 && t>0) {
    float3 pos=eye.xyz+t*d;
    float2 local=(pos.xz-origin.xz)/max(bounds.xz,.001);
    float r=length(local);
    float2 edge=max(abs(local)-float2(.62,.63),0.);
    float ao=exp(-dot(edge,edge)*8.5);
    float3 floorTint = day ? float3(.54,.518,.49) : tint*lerp(.68,.14,night);
    float3 floorColor = showPanorama ? bg : floorTint * (.71+.31*exp(-r*r*.11));
    floorColor+=directLighting(pos,float3(0,1,0),-d,floorTint*.32,.035,28.);
    if(options.w>0 && r<6) floorColor *= (1-.78*ao) * lerp(day?.4:.59,1.,shadow(pos));
    bg=lerp(floorColor,bg,smoothstep(1.7,day?38:8,r));
    bg+=projector(pos,lampL,colorL.rgb)+projector(pos,lampR,colorR.rgb);
  }
  return float4(min(bg*(1-.09*dot(a,a)),65504.),1);
}
// Depth-only effects for unmodified Kunos/CSP shaders. Depth is a positive
// camera-space distance. Store the analytical floor as negative and sky as 0.
Texture2D<float> cameraZ : register(t12);
Texture2DMS<float,4> cameraMS : register(t13);
Texture2D<float> linearZ : register(t14);
Texture2D<float> obscurance : register(t16);
float cameraDepth(float z,float2 pixel) {
  if(z<1.)return lens.x/(z+lens.y);
  if(options.z>0 && eye.y>origin.y) {
    float2 a=pixel*viewport.xy*float2(2,-2)+float2(-1,1);
    float3 ray=forward.xyz+rightDir.xyz*a.x+upDir.xyz*a.y;
    if(ray.y<-.00001) {
      float t=(origin.y-eye.y)/ray.y;
      if(length((eye.xz+ray.xz*t-origin.xz)/max(bounds.xz,.001))<2.)return -t;
    }
  }
  return 0;
}
float LinearPS(float4 p:SV_Position):SV_Target {
  return cameraDepth(cameraZ.Load(int3(p.xy,0)),p.xy);
}
float LinearMSPS(float4 p:SV_Position):SV_Target {
  // Use one actual surface, never average across a silhouette.
  float z=1;
  [unroll] for(int i=0;i<4;i++) z=min(z,cameraMS.Load(int2(p.xy),i));
  return cameraDepth(z,p.xy);
}
float3 rayAt(float2 pixel) {
  return float3((pixel-.5/viewport.xy)*float2(lens.z,-lens.z),1);
}
float zAt(int2 pixel) {
  return abs(linearZ.Load(int3(pixel,0)));
}
float interleavedNoise(int2 pixel) {
  return frac(52.9829189*frac(dot(pixel,float2(.06711056,.00583715))));
}
// A one-pixel depth derivative exposes every triangle on smooth upholstery.
// Fit the tangent over successively wider spans, in reciprocal depth so
// that a tilted plane has the same slope at every scale. Reject samples
// that depart sharply from the previous span (trim, silhouettes or sky).
float surfaceSlope(int2 pixel,int2 axis,float z,float span) {
  float a=linearZ.Load(int3(pixel-axis,0)), b=linearZ.Load(int3(pixel+axis,0));
  bool left=a>0 && (b<=0 || abs(a-z)<abs(b-z));
  float nearZ=left ? a : b;
  float slope=nearZ>0 ? (1.-z/nearZ)*(left ? -lens.w : lens.w) : 0.;
  [unroll] for(int i=0;i<3;i++) {
    int r=max(2,int(round(span*exp2(i-2))));
    float2 depths=float2(linearZ.Load(int3(pixel-axis*r,0)),
                         linearZ.Load(int3(pixel+axis*r,0)));
    float2 slopes=(1.-z/max(depths,1.e-6))*float2(-1,1)*(lens.w/r);
    float2 error=abs(slopes-slope)/(1.+abs(slope));
    float2 weights=step(1.e-6,depths)*(1.-smoothstep(.3,.65,error));
    slope+=dot(weights,slopes-slope)/max(1.5,weights.x+weights.y);
  }
  return slope;
}
float3 surfaceNormal(int2 pixel,float3 pos) {
  // Dither the span to avoid imprints of the sampling offsets at depth edges.
  float jitter=interleavedNoise(pixel.yx);
  float span=clamp(.022*lens.w/pos.z,3.,32.)*(.65+.7*jitter);
  float sx=surfaceSlope(pixel,int2(1,0),pos.z,span);
  float sy=surfaceSlope(pixel,int2(0,1),pos.z,span);
  return normalize(float3(sx,-sy,-1.-dot(float2(sx,-sy),pos.xy/pos.z)));
}
float ambientOcclusion(int2 pixel,float3 pos,float3 n,float noise,float bias) {
  float radius=occlusion.z;
  float pixels=min(160.,radius*lens.w/pos.z);
  float angle=noise*6.2831853;
  float2 dir=float2(cos(angle),sin(angle));
  float sum=0;
  // Spiral disk, biased toward the centre to retain narrow panel seams.
  [unroll] for(int i=0;i<20;i++) {
    int2 at=pixel+int2(round(dir*(1.+pixels*((i+.5)/20.))));
    float z=zAt(at);
    float3 v=rayAt(at+.5)*z-pos;
    float d2=max(dot(v,v),1.e-10);
    float contribution=saturate((dot(n,v)-bias)*rsqrt(d2)-.08);
    sum+=z>0 ? contribution*saturate(1.-d2/(radius*radius)) : 0.;
    dir=dir*-.7373689+float2(-dir.y,dir.x)*.6754903;
  }
  return sum*(3.25/20.);
}
float contactShadow(float3 pos,float3 n,float noise,float bias) {
  float facing=dot(n,sunView.xyz);
  if(facing<=0)return 0;
  float strength=0;
  // March a short ray toward the key light. Reject distant foreground
  // surfaces rather than letting them cast long shadows across the car.
  float thickness=min(.045,occlusion.w*.22);
  [unroll] for(int i=0;i<14;i++) {
    float t=(i+noise+.5)/14.;
    float3 samplePos=pos+sunView.xyz*(occlusion.w*t);
    if(samplePos.z<=0)break;
    int2 at=int2(floor(.5/viewport.xy+samplePos.xy*float2(lens.w,-lens.w)/samplePos.z));
    float z=linearZ.Load(int3(at,0));
    float gap=samplePos.z-z;
    float above=dot(rayAt(at+.5)*z-pos,n);
    if(z>0 && gap>bias && gap<thickness && above>bias) {
      float hit=saturate((above-bias)/max(.002,bias))*(1-smoothstep(.35,1.,t));
      strength=max(strength,hit*(1-smoothstep(.6*thickness,thickness,gap)));
    }
  }
  // Fade near grazing incidence where the light ray skims the receiver.
  return strength*smoothstep(.07,.31,facing);
}
float OcclusionPS(float4 p:SV_Position):SV_Target {
  int2 pixel=int2(p.xy);
  float z=linearZ.Load(int3(pixel,0));
  if(z==0)return 0;
  float3 pos=rayAt(p.xy)*abs(z);
  float noise=interleavedNoise(pixel);
  float3 n=z<0 ? float3(rightDir.y/length(rightDir.xyz),upDir.y/length(upDir.xyz),forward.y)
               : surfaceNormal(pixel,pos);
  float bias=max(.00065,abs(z)*lens.z*.24);
  float ao=0,contact=0;
  if(occlusion.x>0)ao=ambientOcclusion(pixel,pos,n,noise,bias)*occlusion.x;
  if(occlusion.y>0)contact=contactShadow(pos,n,noise,bias)*occlusion.y*.34;
  return min(.78,ao+contact*(1-ao));
}
float4 ApplyOcclusionPS(float4 p:SV_Position):SV_Target {
  int2 pixel=int2(p.xy);
  float center=linearZ.Load(int3(pixel,0));
  if(center==0)return 0;
  // Cross-bilateral filter on signed depth. Prevent noise from bleeding
  // onto the sky or the ground at a silhouette, even at grazing angles.
  float threshold=max(abs(center)*lens.z*4,.005);
  float total=0,sum=0;
  [unroll] for(int y=-2;y<=2;y++) {
    [unroll] for(int x=-2;x<=2;x++) {
      int3 at=int3(pixel+int2(x,y),0);
      float z=linearZ.Load(at);
      float w=exp(-.38*(x*x+y*y))*saturate(1-abs(z-center)/threshold);
      sum+=w*obscurance.Load(at);
      total+=w;
    }
  }
  return float4(0,0,0,sum/total);
}
// Extract before averaging to retain subpixel LEDs. A soft knee on the
// peak channel preserves saturated reds. Limit extreme modded emissives.
float3 bright(float2 uv) {
  float3 c=clamp(hdr.SampleLevel(linearClamp,uv,0).rgb,0.,65504.);
  float peak=max(c.r,max(c.g,c.b));
  float knee=clamp(peak-.8,0.,.8);
  float energy=max(peak-1.2,knee*knee/1.6);
  return c*(energy/(max(peak,.0001)*(1.+energy/48.)));
}
float4 BrightPS(float4 p:SV_Position):SV_Target {
  float2 uv=p.xy*glowSize.xy;
  float2 d=viewport.xy*.5;
  return float4(.25*(bright(uv+d)+bright(uv-d)+bright(uv+float2(d.x,-d.y))+bright(uv+float2(-d.x,d.y))),1);
}
float3 tent(Texture2D src,float2 uv) {
  uint w,h;
  src.GetDimensions(w,h);
  float2 d=1./float2(w,h);
  float3 sum=0;
  [unroll] for(int y=-1;y<=1;++y)
    [unroll] for(int x=-1;x<=1;++x)
      sum+=src.SampleLevel(linearClamp,uv+float2(x,y)*d,0).rgb*((2-abs(x))*(2-abs(y)));
  return sum/16.;
}
float4 DownPS(float4 p:SV_Position):SV_Target {
  return float4(tent(hdr,p.xy*glowSize.xy),1);
}
float4 GlowPS(float4 p:SV_Position):SV_Target {
  float2 uv=p.xy*glowSize.xy;
  return float4(.32*tent(hdr,uv)+.38*tent(glow,uv)+.30*tent(wideGlow,uv),1);
}
float4 PostPS(float4 p:SV_Position):SV_Target {
  float3 c=max(hdr.Load(int3(p.xy,0)).rgb,0.);
  if(grade.w>0)c+=glow.SampleLevel(linearClamp,p.xy*viewport.xy,0).rgb*(.075*grade.w);
  c*=viewport.z;
  if(grade.z>0) {
    // Kunos material output already includes a display transfer. Work on
    // the peak channel for the shoulder to keep coloured lamps saturated.
    c=pow(c,.81);
    float peak=max(c.x,max(c.y,c.z));
    float over=max(peak-.56,0);
    float scale=(min(peak,.56)+.44*over/(over+.44))/max(peak,1e-6);
    float3 curve=c*scale;
    // Return a little detail to bright, nearly white reflections.
    float grey=min(c.x,min(c.y,c.z))/max(peak,1e-6);
    curve=lerp(curve,max(curve,saturate(c)),.22*grey*saturate(over));
    return float4(saturate(curve),1);
  }
  // Lift deep shadows for inspection, then roll off the HDR highlights.
  c=pow(c,.84);
  float3 over=max(c-.69,0);
  c=min(c,.69)+.31*over/(over+.31);
  return float4(saturate(c),1);
}
