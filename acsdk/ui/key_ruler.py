"""Zoomable frame ruler with fixed track labels and draggable keys."""
import math
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt
from ..timeline import MAX_FRAME


class KeyRuler(W.QAbstractScrollArea):
  GUTTER,HEAD,ROW,PAD = 188,29,30,14

  def __init__(self,studio):
    super().__init__()
    self.studio = studio
    self.setAccessibleName('Animation keyframes')
    self.setMinimumSize(450,114)
    self.setMouseTracking(True)
    self.setFocusPolicy(Qt.StrongFocus)
    self.zoom = 1.
    self.drag = None
    self.scrubbing = False
    self.setToolTip('Drag a key to move it. Ctrl+drag copies. Shift+drag offsets a track.\n'
                    'Double-click to insert a key. Right-click for actions. Ctrl+wheel zooms.')

  def horizontal(self):
    return self.horizontalScrollBar()

  def vertical(self):
    return self.verticalScrollBar()

  def scale(self):
    return max(1,self.viewport().width()-self.GUTTER-2*self.PAD)*self.zoom/self.studio.timeline.end

  def x(self,frame):
    return round(self.GUTTER+self.PAD+frame*self.scale()-self.horizontal().value())

  def at(self,x):
    return max(0,min(self.studio.timeline.end,
                     round((x+self.horizontal().value()-self.GUTTER-self.PAD)/self.scale())))

  def refresh(self):
    width = max(0,self.viewport().width()-self.GUTTER-2*self.PAD)
    self.horizontal().setPageStep(width)
    self.horizontal().setRange(0,round(width*(self.zoom-1)))
    rows = len(self.studio.timeline.names())
    height = max(0,self.viewport().height()-self.HEAD)
    self.vertical().setPageStep(height)
    self.vertical().setSingleStep(self.ROW)
    self.vertical().setRange(0,max(0,rows*self.ROW-height))
    self.viewport().update()

  def resizeEvent(self,event):
    super().resizeEvent(event)
    self.refresh()

  def scrollContentsBy(self,dx,dy):
    self.viewport().update()

  def zoom_by(self,amount,anchor=None):
    if anchor is None:
      anchor = self.studio.frame
    previous = self.x(anchor)
    self.zoom = min(128.,max(1.,self.zoom*amount))
    self.refresh()
    self.horizontal().setValue(self.horizontal().value()+self.x(anchor)-previous)

  def wheelEvent(self,event):
    if event.modifiers() & Qt.ControlModifier:
      self.zoom_by(1.3**(event.angleDelta().y()/120),self.at(event.position().x()))
      event.accept()
    else:
      super().wheelEvent(event)

  def follow(self):
    x = self.x(self.studio.frame)
    low,high = self.GUTTER+self.PAD,self.viewport().width()-self.PAD
    if x<low or x>high:
      self.horizontal().setValue(self.horizontal().value()+x-max(low,min(x,high)))
    self.viewport().update()

  def reveal(self,name):
    names = self.studio.timeline.names()
    if name not in names:
      return
    y = names.index(name)*self.ROW
    scroll = self.vertical()
    scroll.setValue(max(y+self.ROW-scroll.pageStep(),min(y,scroll.value())))

  def paintEvent(self,event):
    studio = self.studio
    timeline = studio.timeline
    w,h = self.viewport().width(),self.viewport().height()
    p = G.QPainter(self.viewport())
    try:
      p.fillRect(self.viewport().rect(),G.QColor('#1d2025'))
      names = timeline.names()
      p.fillRect(0,0,w,self.HEAD,G.QColor('#30353b'))
      p.setPen(G.QColor('#afb9c5'))
      p.drawText(C.QRect(12,0,self.GUTTER-15,self.HEAD),Qt.AlignVCenter,
                 f'{len(names)} tracks   /   {timeline.duration:.2f} s')
      p.save()
      p.setClipRect(0,self.HEAD,w,h)
      paths = []
      for i,name in enumerate(names):
        y = self.HEAD+i*self.ROW-self.vertical().value()
        if y+self.ROW<=self.HEAD or y>=h:
          continue
        active = name==studio.name
        line = timeline.tracks.get(name)
        p.fillRect(0,y,w,self.ROW-1,G.QColor('#363331' if active else '#24282e' if i%2 else '#292d34'))
        if active:
          p.fillRect(0,y,3,self.ROW-1,G.QColor('#ff954a'))
        p.setPen(G.QColor('#ffad69' if active else '#dae1ec'))
        label = self.fontMetrics().elidedText(name,Qt.ElideMiddle,self.GUTTER-76)
        p.drawText(C.QRect(12,y,self.GUTTER-70,self.ROW),Qt.AlignVCenter,label)
        p.setPen(G.QColor('#a5b0bc'))
        p.drawText(C.QRect(self.GUTTER-57,y,48,self.ROW),Qt.AlignRight|Qt.AlignVCenter,
                   f'{len(line.keys)} keys' if line else 'baked')
        paths.append((name,y+self.ROW//2,active,line))
      if not names:
        p.setPen(G.QColor('#a4afbd'))
        p.drawText(C.QRect(self.GUTTER+12,self.HEAD+8,w-self.GUTTER-20,48),
                   Qt.AlignVCenter|Qt.TextWordWrap,'Pick a part and add a track, or apply a motion preset.')
      p.restore()
      p.setClipRect(self.GUTTER,0,w-self.GUTTER,h)
      step = max(1,math.ceil(48/self.scale()))
      power = 10**int(math.log10(step))
      step = min(x*power for x in (1,2,5,10) if x*power>=step)
      start = self.at(self.GUTTER)//step*step
      for frame in range(start,min(timeline.end,self.at(w)+step)+1,step):
        x = self.x(frame)
        p.setPen(G.QColor('#41464d'))
        p.drawLine(x,self.HEAD-4,x,h)
        p.setPen(G.QColor('#b8c2ce'))
        p.drawText(C.QRect(x-24,0,48,self.HEAD-3),Qt.AlignCenter,str(frame))
      p.setClipRect(self.GUTTER,self.HEAD,w-self.GUTTER,h-self.HEAD)
      p.setRenderHint(G.QPainter.Antialiasing)
      for name,cy,active,line in paths:
        a,b = (min(line.keys),max(line.keys)) if line else (0,len(timeline.baked[name])-1)
        offset = 0
        if self.drag and self.drag[0]==name and self.drag[1]=='track':
          offset = self.drag[3]-self.drag[2]
        x0,x1 = self.x(a+offset),self.x(b+offset)
        p.setPen(Qt.NoPen)
        p.setBrush(G.QColor('#92522f' if active else '#315b6d' if line else '#494f58'))
        p.drawRoundedRect(C.QRectF(x0-3,cy-7,x1-x0+6,14),4,4)
        if not line:
          continue
        last = -100
        for frame in sorted(line.keys):
          x = self.x(frame+offset)
          if x<self.GUTTER-6 or x>w+6 or x-last<3 and frame!=studio.frame:
            continue
          last = x
          p.setBrush(G.QColor('#ffffff' if active and frame==studio.frame
                              else '#ffa766' if active else '#82d4e5'))
          p.setPen(G.QPen(G.QColor('#101419'),1))
          p.drawPolygon(G.QPolygon([C.QPoint(x+dx,cy+dy) for dx,dy in ((0,-7),(7,0),(0,7),(-7,0))]))
      p.setClipping(False)
      p.setRenderHint(G.QPainter.Antialiasing,False)
      current = self.drag[3] if self.drag else studio.frame
      x = self.x(current)
      if x>=self.GUTTER:
        orange = G.QColor('#ff944e')
        p.setPen(orange)
        p.drawLine(x,0,x,h)
        box = C.QRect(max(self.GUTTER,min(w-42,x-21)),2,42,self.HEAD-5)
        p.fillRect(box,orange)
        p.setPen(G.QColor('#15181a'))
        p.drawText(box,Qt.AlignCenter,str(current))
    finally:
      p.end()

  def target(self,event):
    x,y = event.position().toTuple()
    names = self.studio.timeline.names()
    i = int((y-self.HEAD+self.vertical().value())//self.ROW)
    name = names[i] if y>=self.HEAD and 0<=i<len(names) else ''
    return name,self.at(x)

  def mousePressEvent(self,event):
    s = self.studio
    s.stop()
    name,frame = self.target(event)
    if name:
      s.select(name)
    if event.position().x()<self.GUTTER:
      return
    track = s.timeline.tracks.get(name)
    nearest = None
    if track:
      closest = min(track.keys,key=lambda k:abs(self.x(k)-event.position().x()))
      if abs(self.x(closest)-event.position().x())<=7:
        nearest = closest
    if event.button()==Qt.RightButton:
      if not track:
        return
      s.seek(frame if nearest is None else nearest)
      menu = W.QMenu(self)
      menu.addAction('Insert key',s.insert_key)
      menu.addAction('Copy key',s.copy_key)
      menu.addAction('Paste key',s.paste_key).setEnabled(s.clipboard is not None)
      menu.addAction('Delete key',s.remove_key).setEnabled(nearest is not None and len(track.keys)>1)
      menu.exec(event.globalPosition().toPoint())
      return
    if event.button()!=Qt.LeftButton:
      return
    if track and event.modifiers()&Qt.ShiftModifier:
      self.drag = name,'track',frame,frame
    elif nearest is not None:
      s.seek(nearest)
      self.drag = name,'copy' if event.modifiers()&Qt.ControlModifier else 'key',nearest,nearest
    else:
      self.scrubbing = True
      s.seek(frame)

  def mouseMoveEvent(self,event):
    if self.drag:
      name,mode,source,_ = self.drag
      dest = self.at(event.position().x())
      if mode=='track':
        keys = self.studio.timeline.tracks[name].keys
        dest = max(source-min(keys),min(dest,source+MAX_FRAME-max(keys)))
      self.drag = name,mode,source,dest
      self.viewport().update()
    elif self.scrubbing:
      self.studio.seek(self.at(event.position().x()))

  def mouseReleaseEvent(self,event):
    self.scrubbing = False
    if self.drag:
      name,mode,source,dest = self.drag
      self.drag = None
      if source!=dest:
        self.studio.move(name,mode,source,dest)
      self.viewport().update()

  def mouseDoubleClickEvent(self,event):
    name,frame = self.target(event)
    if name in self.studio.timeline.tracks and event.position().x()>=self.GUTTER:
      self.studio.select(name)
      self.studio.seek(frame)
      self.studio.insert_key()
