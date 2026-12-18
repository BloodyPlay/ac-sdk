"""Static pit surroundings and a six-face reflection probe, owned by ModelView."""
import numpy as np


# Car faces +Z. This is a showroom approximation on horizontal surfaces.
BEAMS = """
uniform vec4 uBeam;
vec3 headlight(vec3 p) {
  float d = p.z - uBeam.y;
  if (uBeam.w == 0. || d <= 0.) return vec3(0.);
  bool high = uBeam.w > 1.;
  float width = .30 + d * (high ? .14 : .24);
  float x = abs(p.x - uBeam.x) - uBeam.z;
  float falloff = exp(-x*x / (width*width)) * smoothstep(0., 1.4, d)
                * (1.-smoothstep(2., high ? 26. : 11., d));
  return vec3(1., .89, .73) * falloff * (high ? .48 : .22);
}
"""


FRAGMENT = """
#version 330 core
in vec3 vPos;
in vec3 vNormal;
in vec2 vUv;
in vec4 vLight;
uniform sampler2D diffuseMap, detailMap;
uniform sampler2DShadow shadowMap;
uniform bool detail, shadows, transparent;
uniform float cutoff;
uniform vec3 sun, extent;
out vec4 color;
""" + BEAMS + """
void main(){
  vec4 c = texture(diffuseMap, vUv);
  if (c.a < cutoff) discard;
  vec3 n = normalize(vNormal);
  float lighting = max(0., dot(n, sun));
  if (detail) {
    vec3 grain = texture(detailMap, vPos.xz * .97, -.95).rgb;
    c.rgb *= (.27 + 1.10 * grain);
  }
  vec3 rgb = c.rgb * (.49 + .83 * lighting);
  if (!detail && !transparent && cutoff == 0.0) {
    rgb += vec3(1.,1.,.96) * 1.55 * lighting * pow(max(c.r - c.b, 0.), .6);
  }
  vec3 p = vLight.xyz / vLight.w * .5 + .5;
  if (shadows && all(greaterThan(p, vec3(0))) && all(lessThan(p, vec3(1)))) {
    float shade = 0.;
    for(int x=-1; x<=1; ++x) for(int y=-1; y<=1; ++y)
      shade += texture(shadowMap, vec3(p.xy + vec2(x,y)*.00085,p.z-.001));
    rgb *= mix(vec3(.14,.155,.205), vec3(1), shade/9.);
    vec2 under = abs(vPos.xz) / max(extent.xz, vec2(.01));
    rgb *= 1. - .68 * (1.-smoothstep(.72,1.08,max(under.x,under.y)));
  }
  float haze = 1.-exp(-.00036*length(vPos));
  rgb += headlight(vPos) * smoothstep(.5, .95, abs(n.y)) * (1.-smoothstep(.15,.55,abs(vPos.y)));
  color = vec4(mix(rgb, vec3(.71,.81,.92), haze), transparent ? c.a : 1.);
}
"""


class Track:
  def __init__(self, gl, view, data):
    from ..viewer import MAIN_VS
    self.program, self.loc = view._link(gl, MAIN_VS, FRAGMENT)
    self.textures = {}
    self.batches = []
    self.cube = gl.glGenTextures(1)
    gl.glActiveTexture(gl.GL_TEXTURE0)
    for name, (w, h, rgba) in data.textures.items():
      tex = gl.glGenTextures(1)
      self.textures[name] = tex
      gl.glBindTexture(gl.GL_TEXTURE_2D, tex)
      gl.glTexImage2D(gl.GL_TEXTURE_2D, 0, gl.GL_RGBA8, w, h, 0,
                      gl.GL_RGBA, gl.GL_UNSIGNED_BYTE, rgba)
      gl.glGenerateMipmap(gl.GL_TEXTURE_2D)
      gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MIN_FILTER, gl.GL_LINEAR_MIPMAP_LINEAR)
    for v, i, name, detail, cutoff, blend in data.parts:
      if name in self.textures:
        self.batches.append((view._make_vao(gl, v, i), len(i), self.textures[name],
                             self.textures.get(detail, 0), cutoff, blend))
    self.capture(gl, view)

  def release(self, gl):
    gl.glDeleteTextures([self.cube, *self.textures.values()])
    for (vao, vbo, ebo), *_ in self.batches:
      gl.glDeleteVertexArrays(1, [vao])
      gl.glDeleteBuffers(2, [vbo, ebo])
    gl.glDeleteProgram(self.program)

  def draw(self, gl, view, vp, light=None):
    gl.glUseProgram(self.program)
    loc = self.loc
    capture = light is None
    gl.glUniform4f(loc('uBeam'), *((0, 0, 0, 0) if capture else view.beam))
    transform = np.eye(4)
    if light is not None:
      lo, hi = view.scene.bounds
      transform[1, 3] = lo[1] - .002
      gl.glUniform3f(loc('extent'), *((hi - lo) * .5))
    else:
      light = np.eye(4)
    gl.glUniformMatrix4fv(loc('uViewProj'), 1, gl.GL_TRUE, (vp @ transform).astype('f'))
    gl.glUniformMatrix4fv(loc('uLightViewProj'), 1, gl.GL_TRUE, (light @ transform).astype('f'))
    gl.glUniform3f(loc('sun'), *view.SUN)
    gl.glUniform1i(loc('diffuseMap'), 0)
    gl.glUniform1i(loc('detailMap'), 1)
    gl.glUniform1i(loc('shadowMap'), 3)
    gl.glUniform1i(loc('shadows'), int(view.shadows and view.lit and not capture))
    gl.glActiveTexture(gl.GL_TEXTURE3)
    gl.glBindTexture(gl.GL_TEXTURE_2D, view._shadow_tex or 0)
    gl.glDisable(gl.GL_CULL_FACE)
    gl.glDisable(gl.GL_BLEND)
    gl.glDepthMask(gl.GL_TRUE)
    gl.glEnable(gl.GL_DEPTH_TEST)
    gl.glBlendFunc(gl.GL_SRC_ALPHA, gl.GL_ONE_MINUS_SRC_ALPHA)
    for (vao, _, _), count, tex, detail, cutoff, blend in self.batches:
      if blend:
        gl.glEnable(gl.GL_BLEND)
        gl.glDepthMask(gl.GL_FALSE)
      gl.glActiveTexture(gl.GL_TEXTURE0)
      gl.glBindTexture(gl.GL_TEXTURE_2D, tex)
      gl.glActiveTexture(gl.GL_TEXTURE1)
      gl.glBindTexture(gl.GL_TEXTURE_2D, detail)
      gl.glUniform1i(loc('detail'), int(bool(detail)))
      gl.glUniform1i(loc('transparent'), int(blend))
      gl.glUniform1f(loc('cutoff'), cutoff)
      gl.glBindVertexArray(vao)
      gl.glDrawElements(gl.GL_TRIANGLES, count, gl.GL_UNSIGNED_INT, None)
    gl.glDepthMask(gl.GL_TRUE)
    gl.glDisable(gl.GL_BLEND)
    gl.glBindVertexArray(0)

  def capture(self, gl, view):
    from ..viewer import _perspective, _look_at
    size = 512
    cube = gl.GL_TEXTURE_CUBE_MAP
    gl.glActiveTexture(gl.GL_TEXTURE5)
    gl.glBindTexture(cube, self.cube)
    for wrap in (gl.GL_TEXTURE_WRAP_S, gl.GL_TEXTURE_WRAP_T, gl.GL_TEXTURE_WRAP_R):
      gl.glTexParameteri(cube, wrap, gl.GL_CLAMP_TO_EDGE)
    gl.glTexParameteri(cube, gl.GL_TEXTURE_MIN_FILTER, gl.GL_LINEAR_MIPMAP_LINEAR)
    gl.glEnable(gl.GL_TEXTURE_CUBE_MAP_SEAMLESS)
    fbo = gl.glGenFramebuffers(1)
    depth = gl.glGenRenderbuffers(1)
    try:
      gl.glBindFramebuffer(gl.GL_FRAMEBUFFER, fbo)
      gl.glBindRenderbuffer(gl.GL_RENDERBUFFER, depth)
      gl.glRenderbufferStorage(gl.GL_RENDERBUFFER, gl.GL_DEPTH_COMPONENT24, size, size)
      gl.glFramebufferRenderbuffer(gl.GL_FRAMEBUFFER, gl.GL_DEPTH_ATTACHMENT,
                                   gl.GL_RENDERBUFFER, depth)
      gl.glViewport(0, 0, size, size)
      eye = np.array([0., 1., 0.])
      for i in range(6):
        face = gl.GL_TEXTURE_CUBE_MAP_POSITIVE_X + i
        gl.glActiveTexture(gl.GL_TEXTURE5)
        gl.glTexImage2D(face, 0, gl.GL_RGBA8, size, size, 0, gl.GL_RGBA, gl.GL_UNSIGNED_BYTE, None)
      for i in range(6):
        face = gl.GL_TEXTURE_CUBE_MAP_POSITIVE_X + i
        gl.glFramebufferTexture2D(gl.GL_FRAMEBUFFER, gl.GL_COLOR_ATTACHMENT0, face, self.cube, 0)
        if gl.glCheckFramebufferStatus(gl.GL_FRAMEBUFFER) != gl.GL_FRAMEBUFFER_COMPLETE:
          raise RuntimeError('Cannot create reflection map')
        direction = np.eye(3)[i//2] * (1 if i%2 == 0 else -1)
        up = [0, 0, direction[1]] if i//2 == 1 else [0,-1,0]
        vp = _perspective(90, 1, .05, 3000) @ _look_at(eye, eye + direction, up)
        gl.glDepthMask(gl.GL_TRUE)
        gl.glClear(gl.GL_COLOR_BUFFER_BIT | gl.GL_DEPTH_BUFFER_BIT)
        view._draw_sky(gl, vp, capture=True)
        self.draw(gl, view, vp)
      gl.glActiveTexture(gl.GL_TEXTURE5)
      gl.glGenerateMipmap(cube)
    finally:
      gl.glBindFramebuffer(gl.GL_FRAMEBUFFER, view.defaultFramebufferObject())
      gl.glDeleteRenderbuffers(1, [depth])
      gl.glDeleteFramebuffers(1, [fbo])
