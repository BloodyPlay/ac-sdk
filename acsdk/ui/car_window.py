"""Car structure window: wheels, suspension, steering and cockpit nodes."""

from __future__ import annotations

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import carcheck, kn5

COL_OK = QtGui.QColor(92, 184, 112)
COL_WARN = QtGui.QColor(232, 168, 56)
COL_ERR = QtGui.QColor(224, 92, 80)
COL_INFO = QtGui.QColor(120, 160, 220)
COL_MUTED = QtGui.QColor(130, 134, 142)
ICONS = {'error': '⛔', 'warning': '⚠', 'info': 'ℹ'}


def _slot_state(report, name):
  levels = [i.level for i in report.issues if i.target == name]
  s = report.slot(name)
  if not s.found:
    return s.missing_level if s.missing_level != 'info' else 'absent'
  if 'error' in levels:
    return 'error'
  if 'warning' in levels:
    return 'warning'
  return 'ok'


def _state_color(state):
  return {'ok': COL_OK, 'warning': COL_WARN, 'error': COL_ERR,
          'absent': COL_MUTED}.get(state, COL_MUTED)


class CarDiagram(QtWidgets.QWidget):
  """Top-down schematic. Front is up; the car's left (+X) is on the left."""

  clicked = QtCore.Signal(str)

  def __init__(self):
    super().__init__()
    self.report = None
    self.selected = None
    self.setMinimumSize(300, 420)
    self._hit = []

  def set_report(self, report):
    self.report = report
    self.update()

  def set_selected(self, name):
    self.selected = name
    self.update()

  def _layout(self):
    r = self.report
    pts = []
    for s in r.slots.values():
      if s.position is not None:
        pts.append(s.position)
      if s.bbox is not None:
        pts += [s.bbox[0], s.bbox[1]]
    if r.bounds is not None:
      pts += [r.bounds[0], r.bounds[1]]
    if not pts:
      pts = [np.array([-1, 0, -2.0]), np.array([1, 0, 2.0])]
    pts = np.array(pts)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    # Front direction: +1 if front wheels have larger Z than rear
    def z(names):
      v = [r.slot(n).position[2] for n in names
           if r.slot(n).found and r.slot(n).position is not None]
      return np.mean(v) if v else None
    fz, rz = z(['WHEEL_LF', 'WHEEL_RF']), z(['WHEEL_LR', 'WHEEL_RR'])
    front = 1 if fz is None or rz is None or fz >= rz else -1
    margin = 40
    w, h = self.width() - 2 * margin, self.height() - 2 * margin - 20
    sx = max(hi[0] - lo[0], 0.5)
    sz = max(hi[2] - lo[2], 0.5)
    scale = min(w / sx, h / sz) * 0.9
    cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
    ox, oy = self.width() / 2, self.height() / 2 + 10

    def to_screen(x, zz):
      # +X (car's left) is drawn on the left, front is up
      return QtCore.QPointF(ox - (x - cx) * scale,
                            oy - (zz - cz) * scale * front)
    return to_screen, scale, front

  def paintEvent(self, _e):
    p = QtGui.QPainter(self)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.fillRect(self.rect(), self.palette().color(QtGui.QPalette.Base))
    self._hit = []
    if self.report is None:
      return
    r = self.report
    to_screen, scale, front = self._layout()
    text = self.palette().color(QtGui.QPalette.Text)

    # Body outline
    if r.bounds is not None:
      lo, hi = r.bounds
      a, b = to_screen(lo[0], lo[2]), to_screen(hi[0], hi[2])
      rect = QtCore.QRectF(a, b).normalized()
      p.setPen(QtGui.QPen(COL_MUTED, 1.5))
      p.setBrush(QtGui.QColor(60, 64, 72, 120))
      p.drawRoundedRect(rect, 18, 18)
      p.setPen(COL_MUTED)
      p.drawText(QtCore.QRectF(rect.left(), rect.top() - 22, rect.width(), 20),
                 Qt.AlignCenter, '▲ FRONT')

    # Axle lines
    pen = QtGui.QPen(COL_MUTED, 1, Qt.DashLine)
    p.setPen(pen)
    for a, b in (('WHEEL_LF', 'WHEEL_RF'), ('WHEEL_LR', 'WHEEL_RR'),
                 ('WHEEL_LF', 'WHEEL_LR'), ('WHEEL_RF', 'WHEEL_RR')):
      sa, sb = r.slot(a), r.slot(b)
      if sa.position is not None and sb.position is not None:
        p.drawLine(to_screen(sa.position[0], sa.position[2]),
                   to_screen(sb.position[0], sb.position[2]))

    # Wheels
    for c in carcheck.CORNERS:
      name = f'WHEEL_{c}'
      s = r.slot(name)
      state = _slot_state(r, name)
      col = _state_color(state)
      if s.found and s.position is not None:
        dims = carcheck.wheel_dimensions(s)
        dia, width = dims if dims else (0.6, 0.22)
        centre = s.center if s.center is not None else s.position
        c_pt = to_screen(centre[0], centre[2])
        rect = QtCore.QRectF(0, 0, max(width * scale, 8), max(dia * scale, 12))
        rect.moveCenter(c_pt)
        p.setBrush(QtGui.QColor(col.red(), col.green(), col.blue(), 90))
        p.setPen(QtGui.QPen(col, 3 if self.selected == name else 1.6))
        p.drawRoundedRect(rect, 4, 4)
        # pivot
        pv = to_screen(s.position[0], s.position[2])
        p.setPen(QtGui.QPen(text, 1.2))
        p.drawLine(pv + QtCore.QPointF(-5, 0), pv + QtCore.QPointF(5, 0))
        p.drawLine(pv + QtCore.QPointF(0, -5), pv + QtCore.QPointF(0, 5))
        self._hit.append((rect.adjusted(-6, -6, 6, 6), name))
        label_pos = rect.center() + QtCore.QPointF(
          (-1 if c[0] == 'L' else 1) * (rect.width() / 2 + 34), 0)
      else:
        # Placeholder where the wheel is expected (mirror of its partner)
        mirror = {'LF': 'RF', 'RF': 'LF', 'LR': 'RR', 'RR': 'LR'}[c]
        m = r.slot(f'WHEEL_{mirror}')
        if m.position is None:
          continue
        q = to_screen(-m.position[0], m.position[2])
        rect = QtCore.QRectF(0, 0, 0.22 * scale, 0.62 * scale)
        rect.moveCenter(q)
        p.setBrush(Qt.NoBrush)
        p.setPen(QtGui.QPen(col, 1.6, Qt.DashLine))
        p.drawRoundedRect(rect, 4, 4)
        self._hit.append((rect, name))
        label_pos = rect.center() + QtCore.QPointF(
          (-1 if c[0] == 'L' else 1) * (rect.width() / 2 + 34), 0)
      p.setPen(col)
      f = p.font()
      f.setBold(True)
      p.setFont(f)
      p.drawText(QtCore.QRectF(label_pos.x() - 40, label_pos.y() - 10, 80, 20),
                 Qt.AlignCenter, c)
      f.setBold(False)
      p.setFont(f)

    # Suspension markers
    for c in carcheck.CORNERS:
      name = f'SUSP_{c}'
      s = r.slot(name)
      if s.position is None:
        continue
      col = _state_color(_slot_state(r, name))
      q = to_screen(s.position[0], s.position[2])
      p.setPen(QtGui.QPen(col, 2))
      p.setBrush(Qt.NoBrush)
      p.drawEllipse(q, 7, 7)
      self._hit.append((QtCore.QRectF(q.x() - 9, q.y() - 9, 18, 18), name))

    # Steering wheel
    s = r.slot('STEER_HR')
    if s.position is not None:
      col = _state_color(_slot_state(r, 'STEER_HR'))
      q = to_screen(s.position[0], s.position[2])
      p.setPen(QtGui.QPen(col, 2.2))
      p.drawEllipse(q, 10, 10)
      p.drawLine(q + QtCore.QPointF(-10, 0), q + QtCore.QPointF(10, 0))
      p.drawText(QtCore.QRectF(q.x() - 60, q.y() + 12, 120, 18),
                 Qt.AlignCenter, 'STEER_HR')
      self._hit.append((QtCore.QRectF(q.x() - 12, q.y() - 12, 24, 24),
                        'STEER_HR'))

    # Legend
    p.setPen(COL_MUTED)
    p.drawText(QtCore.QRectF(8, self.height() - 22, self.width() - 16, 20),
               Qt.AlignLeft | Qt.AlignVCenter,
               'Top view · ○ SUSP · ✛ node pivot · left of car = +X')

  def mousePressEvent(self, e):
    for rect, name in self._hit:
      if rect.contains(e.position()):
        self.clicked.emit(name)
        return


class CarStructureWindow(QtWidgets.QMainWindow):
  """Shows how the model maps onto the nodes AC needs for a car."""

  select_node = QtCore.Signal(object)   # kn5.Node
  model_changed = QtCore.Signal()

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setWindowTitle('Car structure')
    self.setWindowFlag(Qt.Window, True)
    self.resize(1150, 720)
    self.model = None
    self.report = None
    self.layout = None

    central = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(central)
    head = QtWidgets.QHBoxLayout()
    self.summary = QtWidgets.QLabel()
    self.summary.setTextFormat(Qt.RichText)
    refresh = QtWidgets.QPushButton('Refresh')
    refresh.clicked.connect(self.refresh)
    head.addWidget(self.summary, 1)
    head.addWidget(refresh)
    lay.addLayout(head)

    split = QtWidgets.QSplitter()
    self.diagram = CarDiagram()
    self.diagram.clicked.connect(self._select_slot)
    split.addWidget(self.diagram)

    right = QtWidgets.QWidget()
    rl = QtWidgets.QVBoxLayout(right)
    rl.setContentsMargins(0, 0, 0, 0)
    self.table = QtWidgets.QTreeWidget()
    self.table.setHeaderLabels(['Node', 'Status', 'Position (x, y, z)',
                                'In game (from data)', 'Size',
                                'Attached meshes'])
    self.table.setRootIsDecorated(True)
    self.table.setAlternatingRowColors(True)
    self.table.itemSelectionChanged.connect(self._row_selected)
    hdr = self.table.header()
    hdr.setSectionResizeMode(5, QtWidgets.QHeaderView.Stretch)
    rl.addWidget(self.table, 3)

    fixes = QtWidgets.QHBoxLayout()
    self.b_susp = QtWidgets.QPushButton('Create missing SUSP_ at wheels')
    self.b_susp.clicked.connect(self._fix_susp)
    self.b_centre = QtWidgets.QPushButton('Centre node on its meshes')
    self.b_centre.clicked.connect(self._fix_centre)
    self.b_wrap = QtWidgets.QPushButton('Turn mesh into empty + mesh')
    self.b_wrap.clicked.connect(self._fix_wrap)
    self.b_add = QtWidgets.QPushButton('Add empty node…')
    self.b_add.clicked.connect(self._fix_add)
    self.b_auto = QtWidgets.QPushButton('Fix wheels (auto)')
    self.b_auto.setToolTip('Moves tyre/rim meshes into empty WHEEL_ nodes, '
                           'centres WHEEL_ on the tyre and SUSP_ on the wheel')
    self.b_auto.clicked.connect(self._fix_auto)
    self.b_move = QtWidgets.QPushButton('Move wheel meshes here')
    self.b_move.setToolTip('Moves tyre/rim meshes that sit in SUSP_ into '
                           'this WHEEL_ node')
    self.b_move.clicked.connect(self._fix_move)
    for b in (self.b_auto, self.b_susp, self.b_centre, self.b_wrap,
              self.b_move,
              self.b_add):
      fixes.addWidget(b)
    fixes.addStretch(1)
    rl.addLayout(fixes)

    self.issues = QtWidgets.QTreeWidget()
    self.issues.setHeaderLabels(['', 'Problem', 'Node'])
    self.issues.setRootIsDecorated(False)
    self.issues.header().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
    self.issues.itemClicked.connect(
      lambda it, _c: self._select_slot(it.text(2)))
    rl.addWidget(self.issues, 2)
    split.addWidget(right)
    split.setSizes([380, 770])
    lay.addWidget(split, 1)
    self.setCentralWidget(central)

  # Data
  def set_model(self, model, title='', layout=None):
    self.model = model
    self.layout = layout
    self.setWindowTitle(f'Car structure — {title}' if title else
                        'Car structure')
    self.refresh()

  def refresh(self):
    if self.model is None:
      return
    keep = self._current_slot()
    self.report = carcheck.analyze(self.model)
    r = self.report
    self._physics_issues()
    self.diagram.set_report(r)
    errors = sum(1 for i in r.issues if i.level == 'error')
    warns = sum(1 for i in r.issues if i.level == 'warning')

    def m(v):
      return f'{v:.3f} m' if v is not None else '—'
    state = ('<span style="color:#5cb870"><b>Ready to drive</b></span>'
             if errors == 0 else
             f'<span style="color:#e05c50"><b>{errors} error(s)</b></span>')
    self.summary.setText(
      f'{state} · {warns} warning(s) · wheelbase {m(r.wheelbase)} · '
      f'front track {m(r.front_track)} · rear track {m(r.rear_track)}')
    self._fill_table()
    self._fill_issues()
    if keep:
      self._select_slot(keep, emit=False)
    self._update_buttons()

  def _fill_table(self):
    self.table.blockSignals(True)
    self.table.clear()
    groups = {}
    r = self.report
    for name, s in r.slots.items():
      g = groups.get(s.group)
      if g is None:
        g = QtWidgets.QTreeWidgetItem([s.group])
        f = g.font(0)
        f.setBold(True)
        g.setFont(0, f)
        g.setFirstColumnSpanned(True)
        self.table.addTopLevelItem(g)
        groups[s.group] = g
      state = _slot_state(r, name)
      status = {'ok': '✔ OK', 'warning': '⚠ Check', 'error': '⛔ Problem',
                'absent': '— optional'}[state] if s.found or \
        state != 'absent' else '— optional'
      if not s.found and state in ('error', 'warning'):
        status = '⛔ Missing' if state == 'error' else '⚠ Missing'
      pos = '' if s.position is None else \
        '{:+.3f}, {:+.3f}, {:+.3f}'.format(*s.position)
      size = ''
      if name.startswith('WHEEL_'):
        dims = carcheck.wheel_dimensions(s)
        if dims:
          size = f'⌀ {dims[0] * 1000:.0f} × {dims[1] * 1000:.0f} mm'
      meshes = ', '.join(n for n, _v in s.meshes[:6])
      if len(s.meshes) > 6:
        meshes += f' … (+{len(s.meshes) - 6})'
      phys = ''
      if self.layout is not None and name in self.layout.positions:
        pp = self.layout.positions[name]
        phys = '{:+.3f}, {:+.3f}, {:+.3f}'.format(*pp)
        if s.position is not None:
          d = float(np.linalg.norm(pp - s.position))
          phys += f'   (Δ {d * 1000:.0f} mm)'
      if name.startswith('WHEEL_') and self.layout is not None:
        t = self.layout.tyres.get('front' if name[7] == 'F' else 'rear')
        if t:
          size += f'   data ⌀ {t[0] * 2000:.0f} × {t[1] * 1000:.0f}'
      it = QtWidgets.QTreeWidgetItem([name, status, pos, phys, size, meshes])
      it.setData(0, Qt.UserRole, name)
      it.setForeground(1, QtGui.QBrush(_state_color(state)))
      it.setToolTip(0, s.description)
      for mname, nv in s.meshes:
        child = QtWidgets.QTreeWidgetItem(['', '', '', '', '', f'{mname}  '
                                           f'({nv:,} vertices)'])
        child.setData(0, Qt.UserRole, name)
        child.setForeground(5, QtGui.QBrush(COL_MUTED))
        it.addChild(child)
      g.addChild(it)
    self.table.expandAll()
    for i in range(self.table.topLevelItemCount()):
      g = self.table.topLevelItem(i)
      for j in range(g.childCount()):
        g.child(j).setExpanded(False)
    for c in range(5):
      self.table.resizeColumnToContents(c)
    self.table.blockSignals(False)

  def _physics_issues(self):
    """Compare the model with where the car's data puts the wheels."""
    lay = self.layout
    r = self.report
    if lay is None:
      return
    for name, pp in lay.positions.items():
      s = r.slot(name)
      if s is None or s.position is None:
        continue
      d = float(np.linalg.norm(pp - s.position))
      if d > 0.005:
        r.issues.append(carcheck.Issue(
          'info', f'In game this node is moved {d * 1000:.0f} mm (to '
          '{:+.3f}, {:+.3f}, {:+.3f}) by the car data.'.format(*pp), name))
    for c in carcheck.CORNERS:
      s = r.slot(f'WHEEL_{c}')
      t = lay.tyres.get('front' if c[1] == 'F' else 'rear')
      dims = carcheck.wheel_dimensions(s) if s else None
      if t and dims and abs(dims[0] - 2 * t[0]) > 0.01:
        r.issues.append(carcheck.Issue(
          'warning', f'Model tyre is {dims[0] * 1000:.0f} mm across, tyres.ini '
          f'says {t[0] * 2000:.0f} mm (RADIUS={t[0]:g}); the car will float '
          'or sink.', s.name))
    for m in lay.missing:
      r.issues.append(carcheck.Issue('info', f'Not in data: {m}', ''))
    order = {'error': 0, 'warning': 1, 'info': 2}
    r.issues.sort(key=lambda i: order.get(i.level, 3))

  def _fill_issues(self):
    self.issues.clear()
    for i in self.report.issues:
      it = QtWidgets.QTreeWidgetItem([ICONS.get(i.level, ''), i.message,
                                      i.target])
      it.setToolTip(1, i.message)
      self.issues.addTopLevelItem(it)
    if not self.report.issues:
      self.issues.addTopLevelItem(QtWidgets.QTreeWidgetItem(
        ['✔', 'No problems found.', '']))

  # Selection
  def _current_slot(self):
    it = self.table.currentItem()
    return it.data(0, Qt.UserRole) if it else None

  def _select_slot(self, name, emit=True):
    if not name or self.report is None:
      return
    for i in range(self.table.topLevelItemCount()):
      g = self.table.topLevelItem(i)
      for j in range(g.childCount()):
        it = g.child(j)
        if it.data(0, Qt.UserRole) == name:
          self.table.blockSignals(not emit)
          self.table.setCurrentItem(it)
          self.table.blockSignals(False)
    self.diagram.set_selected(name)
    self._update_buttons()

  def _row_selected(self):
    name = self._current_slot()
    self.diagram.set_selected(name)
    self._update_buttons()
    s = self.report.slot(name) if self.report and name else None
    if s and s.node is not None:
      self.select_node.emit(s.node)

  def _update_buttons(self):
    r = self.report
    name = self._current_slot()
    s = r.slot(name) if r and name else None
    self.b_susp.setEnabled(bool(r) and any(
      r.slot(f'WHEEL_{c}').found and not r.slot(f'SUSP_{c}').found
      for c in carcheck.CORNERS))
    self.b_centre.setEnabled(bool(s and s.found and s.is_dummy and
                                  s.bbox is not None))
    self.b_wrap.setEnabled(bool(s and s.found and not s.is_dummy))
    self.b_add.setEnabled(bool(s and not s.found))
    self.b_move.setEnabled(bool(
      s and s.found and name.startswith('WHEEL_') and
      carcheck.wheel_mesh_candidates(self.model, name[6:])))

  # Fixes
  def _changed(self, msg):
    self.model_changed.emit()
    self.refresh()
    self.statusBar().showMessage(msg, 6000)

  def _fix_susp(self):
    made = carcheck.create_missing_suspension(self.model)
    if made:
      self._changed('Created ' + ', '.join(made))

  def _fix_centre(self):
    name = self._current_slot()
    if name and carcheck.recentre_dummy(self.model, name):
      self._changed(f'{name} moved to the centre of its meshes')

  def _fix_wrap(self):
    name = self._current_slot()
    s = self.report.slot(name) if name else None
    if s and s.node is not None and s.node.is_mesh:
      carcheck.wrap_mesh_in_dummy(self.model, s.node, name)
      self._changed(f'{name} is now an empty node containing {name}_MESH')

  def _fix_auto(self):
    done = carcheck.prepare_wheels(self.model)
    if not done:
      self.statusBar().showMessage('Wheels are already in order', 6000)
      return
    self._changed('; '.join(done))
    QtWidgets.QMessageBox.information(self, 'Fix wheels', '\n'.join(done))

  def _fix_move(self):
    name = self._current_slot()
    if not name or not name.startswith('WHEEL_'):
      return
    corner = name[6:]
    cands = carcheck.wheel_mesh_candidates(self.model, corner)
    if not cands:
      return
    r = QtWidgets.QMessageBox.question(
      self, 'Move wheel meshes',
      f'Move these from SUSP_{corner} into {name}?\n\n' +
      '\n'.join(c.name for c in cands[:30]))
    if r != QtWidgets.QMessageBox.Yes:
      return
    moved = carcheck.move_wheel_meshes(self.model, corner, cands)
    self._changed(f'Moved {len(moved)} node(s) into {name}')

  def _fix_add(self):
    name = self._current_slot()
    if not name:
      return
    r = self.report
    guess = np.zeros(3)
    if name.startswith('SUSP_'):
      w = r.slot('WHEEL_' + name[5:])
      if w.position is not None:
        guess = w.position
    elif name.startswith('WHEEL_'):
      mirror = {'LF': 'RF', 'RF': 'LF', 'LR': 'RR', 'RR': 'LR'}[name[6:]]
      m = r.slot('WHEEL_' + mirror)
      if m.position is not None:
        guess = m.position * [-1, 1, 1]
    elif r.bounds is not None:
      guess = (r.bounds[0] + r.bounds[1]) / 2
    dlg = QtWidgets.QDialog(self)
    dlg.setWindowTitle(f'Add {name}')
    form = QtWidgets.QFormLayout(dlg)
    spins = []
    for axis, v in zip('XYZ', guess):
      sp = QtWidgets.QDoubleSpinBox()
      sp.setRange(-100, 100)
      sp.setDecimals(4)
      sp.setSingleStep(0.01)
      sp.setValue(float(v))
      form.addRow(f'{axis} (m)', sp)
      spins.append(sp)
    note = QtWidgets.QLabel('Position in model space. Move meshes into the '
                            'new node with your 3D tool, or place them there '
                            'before re-importing.')
    note.setWordWrap(True)
    form.addRow(note)
    bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok |
                                    QtWidgets.QDialogButtonBox.Cancel)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    form.addRow(bb)
    if dlg.exec() == QtWidgets.QDialog.Accepted:
      carcheck.add_dummy(self.model, name, np.array([s.value() for s in spins]))
      self._changed(f'Added {name}')
