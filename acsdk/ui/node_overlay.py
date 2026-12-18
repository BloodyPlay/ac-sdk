"""Screen-space handles for KN5 transform nodes, shared by GL and D3D views."""
from dataclasses import dataclass
import math

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt


@dataclass
class Handle:
  center: C.QPointF
  tips: list
  nodes: list

  def distance(self,p):
    dx,dy = p.x()-self.center.x(),p.y()-self.center.y()
    best = math.hypot(dx,dy)
    for tip in self.tips:
      x,y = tip.x()-self.center.x(),tip.y()-self.center.y()
      part = max(0.,min(1.,(dx*x+dy*y)/max(.001,x*x+y*y)))
      best = min(best,math.hypot(dx-x*part,dy-y*part))
    return best


def _origins(scene,clips):
  """Use the same local transforms and wheel offsets as the posed geometry."""
  posed = {t.name:clip.local(t.name,frame) for clip,frame in clips
           for t in clip.tracks if len(t.frames)}
  nodes,matrices,groups = [],[],[]
  def visit(node,parent):
    if node.is_mesh:
      return scene.mesh_offsets.get(id(node),(0.,0.,0.))
    local = posed.get(node.name,node.matrix)
    world = local @ parent if local is not None else parent
    children = [visit(child,world) for child in node.children]
    offsets = [tuple(x) for x in children if x is not None]
    offset = offsets[0] if offsets and all(o==offsets[0] for o in offsets) else (0.,0.,0.)
    if node is not scene.model.root:
      nodes.append(node)
      m = world.copy()
      m[3,:3] += offset
      matrices.append(m)
      groups.append(not node.children or any(not child.is_mesh for child in node.children)
                    or node.name.lower().startswith(('empty','dummy','pivot')))
    return offset if children else None
  visit(scene.model.root,np.eye(4))
  return nodes,np.asarray(matrices),np.array(groups,dtype=bool)


def _project(origins,vp,width,height,size,all_nodes,selected):
  nodes,world,groups = origins
  if not nodes or not width or not height:
    return []
  indices = np.flatnonzero(groups | all_nodes | np.array([id(n) in selected for n in nodes]))
  if not len(indices):
    return []
  transforms = world[indices]
  clip = transforms[:,3,:] @ vp.T
  valid = (clip[:,3]>.0001) & (np.abs(clip[:,2])<=clip[:,3]) & np.isfinite(clip).all(axis=1)
  clip,indices,transforms = clip[valid],indices[valid],transforms[valid]
  ndc = clip[:,:2]/clip[:,3:4]
  px = np.array([width/2,-height/2])
  centers = ndc*px+[width/2,height/2]
  # Differentiate the perspective divide along each local axis. Length stays
  # in logical pixels even for tiny, mirrored or non-uniformly scaled nodes.
  axes = transforms[:,:3,:3]
  axes = axes/np.maximum(np.linalg.norm(axes,axis=2,keepdims=True),1e-10)
  vectors = axes @ vp[:,:3].T
  delta = (vectors[:,:,:2]-ndc[:,None,:]*vectors[:,:,3:4])*px
  delta *= size/np.maximum(np.linalg.norm(delta,axis=2).max(axis=1)[:,None,None],1e-8)
  cells,handles,representatives = {},[],{}
  step = max(13.,size*.95)
  def priority(i):
    n = nodes[indices[i]]
    return (not groups[indices[i]],not n.children,clip[i,3])
  for i in sorted(range(len(indices)),key=priority):
    x,y = centers[i]
    if not (-size<=x<width+size and -size<=y<height+size):
      continue
    node = nodes[indices[i]]
    a,b = int(x//step),int(y//step)
    center = C.QPointF(x,y)
    nearby = (h for u in range(a-1,a+2) for v in range(b-1,b+2)
              for h in cells.get((u,v),()))
    near = min(nearby,key=lambda h:C.QLineF(center,h.center).length(),default=None)
    if near is None or C.QLineF(center,near.center).length()>=step:
      near = Handle(center,[],[])
      cells.setdefault((a,b),[]).append(near)
      handles.append(near)
    near.nodes.append(node)
    if len(near.nodes)==1 or id(node) in selected:
      representatives[id(near)] = i
  # Keep the clustering independent of the selection. Only move the displayed
  # axes to the active member after all nodes have been assigned.
  for handle in handles:
    i = representatives[id(handle)]
    x,y = centers[i]
    handle.center = C.QPointF(x,y)
    handle.tips = [C.QPointF(x+dx,y+dy) for dx,dy in delta[i]]
  return handles


class NodeOverlay(W.QWidget):
  """A transparent child keeps markers out of model files and frame captures."""
  def __init__(self,view):
    super().__init__(view)
    self.view = view
    view.node_overlay = self
    self.setAttribute(Qt.WA_TransparentForMouseEvents)
    self.setAttribute(Qt.WA_NoSystemBackground)
    self.setGeometry(view.rect())
    self.hide()
    self.radius = 19
    self.all_nodes = False
    self.selected = set()
    self.handles = []
    self.hover = self.origins = self.key = None
    self.clips = ()
    self.last_click = None
    view.installEventFilter(self)

  def reset(self):
    self.selected.clear()
    self.clips = ()
    self.last_click = self.hover = self.origins = self.key = None
    self.handles = []
    self.sync()

  def configure(self,enabled,all_nodes=False,radius=19):
    self.radius,self.all_nodes = radius,all_nodes
    self.view.setMouseTracking(enabled)
    self.setVisible(enabled)
    self.hover = self.last_click = self.key = None
    self.sync()

  def select(self,nodes):
    self.selected = {id(n) for n in nodes if n and not n.is_mesh}
    self.key = None
    self.sync()

  def pose(self,clips):
    self.clips = tuple(clips)
    self.origins = self.key = None
    self.sync()

  def sync(self):
    if self.isHidden():
      return
    v = self.view
    scene = v.scene
    if not scene or not getattr(scene,'model',None) or not scene.model.root:
      if self.handles:
        self.handles = []
        self.update()
      return
    vp = getattr(v.custom_showroom,'display_projection',None)
    if vp is None:
      vp = v._camera()[0]
    key = (id(scene),vp.tobytes(),v.width(),v.height())
    if self.key==key:
      return
    if self.origins is None:
      self.origins = _origins(scene,self.clips)
    self.handles = _project(self.origins,vp,v.width(),v.height(),self.radius,self.all_nodes,self.selected)
    self.key = key
    self.hover = None
    self.update()

  def eventFilter(self,widget,event):
    if event.type()==C.QEvent.Resize:
      self.setGeometry(widget.rect())
    if self.isHidden():
      return False
    if event.type()==C.QEvent.MouseMove and not event.buttons():
      hit = None if event.modifiers() & Qt.AltModifier else self.hit(event.position())
      if hit is not self.hover:
        self.hover = hit
        self.update()
    elif event.type() in (C.QEvent.Leave,C.QEvent.MouseButtonPress):
      self.hover = None
      self.update()
    return False

  def hit(self,point):
    if self.isHidden():
      return None
    self.sync()
    margin = max(9.,self.radius*.4)
    best,score = None,None
    for h in self.handles:
      d = C.QLineF(h.center,point).length()
      if d>self.radius+margin:
        continue
      gap = h.distance(point)
      if gap<=margin:
        rank = (d>margin,gap,d)
        if score is None or rank<score:
          best,score = h,rank
    return best

  def pick(self,point):
    if self.isHidden():
      return None
    self.sync()
    if self.last_click:
      anchor,key,previous = self.last_click
      if self.key==key and C.QLineF(point,anchor).length()<6:
        # A nearby member's axes may now cover a different pixel.
        for h in self.handles:
          if len(h.nodes)>1:
            for i,n in enumerate(h.nodes):
              if n is previous:
                node = h.nodes[(i+1)%len(h.nodes)]
                self.last_click = anchor,key,node
                return node
    h = self.hit(point)
    self.last_click = (point,self.key,h.nodes[0]) if h else None
    return h.nodes[0] if h else None

  def paintEvent(self,event):
    p = G.QPainter(self)
    try:
      p.setRenderHint(G.QPainter.Antialiasing)
      chosen = lambda h:next((n for n in h.nodes if id(n) in self.selected),None)
      label = None
      thickness = max(4.,self.radius*.25)
      dark = G.QColor(14,20,28,232)
      for h in sorted(self.handles,key=lambda h:(h is self.hover,chosen(h) is not None)):
        active = chosen(h)
        hot = h is self.hover
        color = G.QColor('#ff954a' if active else '#ffffff' if hot else '#9feaff')
        p.setOpacity(1 if hot or active else .86)
        if hot or active:
          label = h,active or h.nodes[0],color
        for outline in (True,False):
          for tip,rgb in zip(h.tips,('#ff575c','#58ea99','#509dff')):
            pen = G.QPen(dark if outline else G.QColor(rgb))
            pen.setWidthF(thickness+(3 if outline else 0))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(h.center,tip)
        radius = thickness*.95+(2 if hot or active else 1)
        p.setPen(G.QPen(dark,2))
        p.setBrush(color)
        p.drawEllipse(h.center,radius,radius)
        if len(h.nodes)>1:
          p.setBrush(dark)
          p.drawEllipse(h.center,2.,2.)
        if hot or active:
          p.setBrush(Qt.NoBrush)
          p.setPen(G.QPen(color,2))
          p.drawEllipse(h.center,radius+4,radius+4)
      if label:
        h,node,color = label
        p.setOpacity(1)
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        fm = p.fontMetrics()
        name = node.name or '(unnamed)'
        if len(h.nodes)>1:
          index = next(i for i,n in enumerate(h.nodes) if n is node)
          name += f'   {index+1}/{len(h.nodes)}'
        text = fm.elidedText(name,Qt.ElideMiddle,min(280,self.width()-24))
        w,height = fm.horizontalAdvance(text)+18,fm.height()+10
        x = max(4.,min(self.width()-w-4.,h.center.x()-w/2))
        y = h.center.y()-self.radius-height-6
        if y<4:
          y = h.center.y()+self.radius+6
        rect = C.QRectF(x,y,w,height)
        p.setPen(Qt.NoPen)
        p.setBrush(dark)
        p.drawRoundedRect(rect,5,5)
        p.setPen(color)
        p.drawText(rect,Qt.AlignCenter,text)
    finally:
      p.end()
