"""Render the reflection with the existing viewport's meshes and textures."""
import ctypes
import numpy as np
from PySide6 import QtCore as C, QtGui as G
from PySide6.QtOpenGL import QOpenGLFramebufferObject as FBO

from .. import viewer

_PROJECT_VS = """
#version 330 core
layout(location = 0) in vec3 aPos;
uniform mat4 uCamera;
uniform mat4 uProjector;
out vec4 vGlass;
void main() {
  gl_Position = uCamera * vec4(aPos,1.);
  vGlass = uProjector * vec4(aPos,1.);
}
"""

_PROJECT_FS = """
#version 330 core
in vec4 vGlass;
uniform sampler2D uReflection;
out vec4 fragColor;
void main() {
  vec2 uv = vGlass.xy/vGlass.w*.5+.5;
  fragColor = vec4(texture(uReflection,uv).rgb,1.);
}
"""

# An orientation reference in model coordinates. A ray is recovered from the
# near plane because the mirror's projection has a custom oblique far plane.
_ROAD = """
#version 330 core
in vec2 vNdc;
uniform mat4 uInv;
uniform vec3 uEye;
uniform float uHeight;
out vec4 fragColor;
float stripe(float d, float halfWidth, float softness) {
  return 1. - smoothstep(halfWidth-softness,halfWidth+softness,abs(d));
}
void main() {
  vec4 a = uInv * vec4(vNdc,-1.,1.);
  vec3 d = normalize(a.xyz/a.w-uEye);
  vec3 mist = vec3(.81,.87,.91);
  vec3 c = mix(mist,vec3(.31,.61,.85),sqrt(clamp(d.y*2.,0.,1.)));
  float theta = atan(d.x,d.z);
  float ridge = .026+.009*sin(18.*theta)+.004*sin(64.*theta)+.002*cos(102.*theta);
  c = mix(vec3(.39,.50,.53),c,smoothstep(ridge-.002,ridge+.002,d.y));
  if (d.y < -.0001) {
    float t = (uHeight-uEye.y)/d.y;
    vec2 p = (uEye + d*t).xz;
    float x = abs(p.x);
    float aa = clamp(t*.00065,.002,.25);
    float grain = fract(42141.32*sin(dot(floor(p*35.),vec2(13.458,22.871))));
    vec3 road = vec3(.27,.29,.315) + .022*grain;
    road += .026*stripe(mod(p.x+1.8,3.6)-1.8,.58,.35);
    vec3 white = vec3(.94,.94,.88);
    road = mix(road,white,stripe(x-5.22,.075,aa));
    road = mix(road,white,stripe(x-1.8,.07,aa)*stripe(mod(p.y,7.)-2.,1.45,3.*aa));
    c = mix(road,vec3(.31,.41,.19)+.06*grain,smoothstep(5.5-aa,5.5+aa,x));
    c = mix(c,mist,smoothstep(18.,145.,t));
  }
  float railDistance = (sign(d.x)*6.45-uEye.x)/d.x;
  if (railDistance>0. && railDistance<155.) {
    vec3 hit = uEye + d * railDistance;
    float h = hit.y-uHeight;
    float post = stripe(mod(hit.z,3.)-1.5,.07,.02);
    float rail = stripe(h-.61,.19,.012);
    vec3 steel = vec3(.66,.7,.74) + .09*cos(58.*h);
    if(mod(hit.z,12.) < .36) steel = vec3(.97,.28,.1);
    vec3 fence = mix(vec3(.34,.36,.38),steel,rail);
    c = mix(c,fence,max(post*step(0.,h)*step(h,.75),rail)*(1.-smoothstep(20.,155.,railDistance)));
  }
  fragColor = vec4(c,1.);
}
"""


def outline(screen,w,h):
  """Convex outline of the projected glass, including its rounded corners."""
  xy = sorted(set(map(tuple,screen)))
  def chain(points):
    out = []
    for p in points:
      while len(out)>1:
        a,b = out[-2:]
        if (b[0]-a[0])*(p[1]-a[1])>(b[1]-a[1])*(p[0]-a[0]):
          break
        out.pop()
      out.append(p)
    return out[:-1]
  return G.QPolygonF([C.QPointF((1+x)*w*.5,(1-y)*h*.5) for x,y in
                      chain(xy)+chain(reversed(xy))])


class MirrorView(viewer.ModelView):
  reflection = C.Signal(G.QImage)
  failed = C.Signal(str)
  size_px = (800,400)

  def __init__(self):
    super().__init__()
    self.pending = self.reflecting = None
    self.framebuffer = self.projector = None
    self.on_glass = True

  def project(self,enabled):
    self.on_glass = enabled
    self.update()

  def clear_preview(self):
    self.pending = self.projector = None
    self.update()

  def preview(self,index,projection):
    self.pending = index,projection
    self.update()

  def _camera(self):
    return self.reflecting if self.reflecting is not None else super()._camera()

  def _draw_sky(self,GL,vp,capture=False):
    if self.reflecting is None:
      return super()._draw_sky(GL,vp,capture)
    if 'mirror' not in self._programs:
      self._programs['mirror'] = self._link(GL,viewer.SKY_VS,_ROAD)
    prog,loc = self._programs['mirror']
    GL.glUseProgram(prog)
    GL.glUniformMatrix4fv(loc('uInv'),1,GL.GL_TRUE,np.linalg.inv(vp).astype(np.float32))
    GL.glUniform3f(loc('uEye'),*self.reflecting[1])
    GL.glUniform1f(loc('uHeight'),float(self.scene.bounds[0][1]))
    GL.glBindVertexArray(self._sky_vao)
    GL.glDepthMask(GL.GL_FALSE)
    GL.glDrawArrays(GL.GL_TRIANGLES,0,3)
    GL.glDepthMask(GL.GL_TRUE)

  def _draw(self,GL,loc,g,ranges=None):
    if self.reflecting is not None and self.flip:
      GL.glFrontFace(GL.GL_CW)
      self.flip = False
    super()._draw(GL,loc,g,ranges)

  def paintGL(self):
    super().paintGL()
    if self.pending is not None:
      self.render_reflection()
    if self.on_glass and self.projector is not None:
      try:
        self.draw_glass()
      except Exception as exc:
        self.projector = None
        self.failed.emit(str(exc))

  def draw_glass(self):
    """Draw only the selected triangles, preserving occlusion by nearer parts."""
    from OpenGL import GL
    if 'project' not in self._programs:
      self._programs['project'] = self._link(GL,_PROJECT_VS,_PROJECT_FS)
    prog,loc = self._programs['project']
    index,projector = self.projector
    GL.glUseProgram(prog)
    GL.glUniformMatrix4fv(loc('uCamera'),1,GL.GL_TRUE,self._camera()[0].astype(np.float32))
    GL.glUniformMatrix4fv(loc('uProjector'),1,GL.GL_TRUE,projector.astype(np.float32))
    GL.glActiveTexture(GL.GL_TEXTURE0)
    GL.glBindTexture(GL.GL_TEXTURE_2D,self.framebuffer.texture())
    GL.glUniform1i(loc('uReflection'),0)
    GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
    GL.glPolygonOffset(-1.,-1.)
    GL.glDepthFunc(GL.GL_LEQUAL)
    try:
      for g in self._gl_batches:
        for mi,offset,count in g.src.ranges:
          if mi==index:
            GL.glBindVertexArray(g.vao)
            GL.glDrawElements(GL.GL_TRIANGLES,count,GL.GL_UNSIGNED_INT,ctypes.c_void_p(offset*4))
            return
    finally:
      GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
      GL.glDepthFunc(GL.GL_LESS)
      GL.glBindTexture(GL.GL_TEXTURE_2D,0)
      GL.glBindVertexArray(0)
      GL.glUseProgram(0)

  def render_reflection(self):
    index,(vp,eye,screen,projector) = self.pending
    self.pending = self.projector = None
    if self.gl_error or not self._gl_batches:
      self.failed.emit(self.gl_error or 'No renderable geometry.')
      return
    from OpenGL import GL
    w,h = self.size_px
    saved = self.ground,self.shadows,self.visible[index]
    try:
      if self.framebuffer is None:
        self.framebuffer = FBO(w,h,FBO.Depth)
      fbo = self.framebuffer
      if not fbo.isValid():
        raise ValueError('Unable to allocate the mirror preview.')
      self.reflecting = vp,eye
      self.flip = True
      self.ground = self.shadows = self.visible[index] = False
      self._rebuild_ranges()
      self._render(GL,fbo.handle(),(w,h))
      image = fbo.toImage()
      frame = outline(screen,w,h)
      shade = G.QPainterPath()
      shade.addRect(0,0,w,h)
      shade.addPolygon(frame)
      shade.closeSubpath()
      with G.QPainter(image) as p:
        p.setRenderHint(G.QPainter.Antialiasing)
        p.fillPath(shade,G.QColor(22,25,30,222))
        p.setPen(G.QPen(G.QColor('#cdd4db'),2))
        p.drawPolygon(frame)
      self.projector = index,projector
      self.reflection.emit(image)
    except Exception as exc:
      self.failed.emit(str(exc))
    finally:
      self.reflecting = None
      self.ground,self.shadows,self.visible[index] = saved
      self._rebuild_ranges()
      GL.glFrontFace(GL.GL_CCW)
      GL.glBindFramebuffer(GL.GL_FRAMEBUFFER,self.defaultFramebufferObject())
      dpr = self.devicePixelRatioF()
      GL.glViewport(0,0,int(self.width()*dpr),int(self.height()*dpr))
