"""Choose an installed car or browse to a donor outside the game folder."""
from pathlib import Path
from PySide6 import QtWidgets as W
from PySide6.QtCore import Qt
from .. import carbase,carfolder
from ..physics_swap import Swap


class DonorPicker(W.QDialog):
  def __init__(self,parent,window):
    super().__init__(parent)
    self.data = Path(window.folder)
    self.swap = None
    self.setWindowTitle('Import physics · '+window.car_title)
    self.resize(630,550)
    lay = W.QVBoxLayout(self)
    lay.setContentsMargins(16,14,16,14)
    lay.setSpacing(10)
    search = W.QHBoxLayout()
    self.search = W.QLineEdit()
    self.search.setPlaceholderText('Find a donor car…')
    self.search.setClearButtonEnabled(True)
    search.addWidget(self.search,1)
    browse = W.QPushButton('Browse folder…')
    browse.clicked.connect(self._browse)
    search.addWidget(browse)
    lay.addLayout(search)
    self.cars = W.QTreeWidget()
    self.cars.setHeaderLabels(['Donor car folder','Source'])
    self.cars.setRootIsDecorated(False)
    self.cars.setAlternatingRowColors(True)
    self.cars.setUniformRowHeights(True)
    self.cars.header().setStretchLastSection(False)
    self.cars.header().setSectionResizeMode(0,W.QHeaderView.Stretch)
    lay.addWidget(self.cars,1)
    self.mode = W.QComboBox()
    self.mode.addItems(['Full physics','Engine only'])
    lay.addWidget(self.mode)
    self.desc = W.QLabel()
    self.desc.setWordWrap(True)
    lay.addWidget(self.desc)
    self.mode.currentIndexChanged.connect(self._describe)
    self._describe()
    self.message = W.QLabel('Select a folder containing data or data.acd. Preview opens before saving.')
    self.message.setWordWrap(True)
    self.message.setTextFormat(Qt.PlainText)
    lay.addWidget(self.message)
    buttons = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
    self.next = buttons.addButton('Preview physics…',W.QDialogButtonBox.AcceptRole)
    self.next.setDefault(True)
    buttons.accepted.connect(self._use)
    buttons.rejected.connect(self.reject)
    lay.addWidget(buttons)
    self.search.textChanged.connect(self._filter)
    self.cars.itemDoubleClicked.connect(lambda *_:self._use())
    owner = window.parent()
    ac = owner._ac_dir() if hasattr(owner,'_ac_dir') else None
    self.root = Path(carfolder.cars_dir(ac)) if ac else self.data.parent.parent
    try:
      for path in sorted(self.root.iterdir(),key=lambda p:p.name.lower()):
        if path!=self.data.parent and ((path/'data.acd').is_file() or (path/'data/car.ini').is_file()):
          self._add(path)
    except OSError as exc:
      self.message.setText(str(exc))
    self._filter('')

  def _add(self,path):
    item = W.QTreeWidgetItem([path.name,'data.acd' if (path/'data.acd').is_file() else 'data'])
    item.setToolTip(0,str(path))
    item.setData(0,Qt.UserRole,str(path))
    self.cars.addTopLevelItem(item)
    return item

  def _describe(self):
    self.desc.setText('Replace the torque curve, engine and engine controllers. Keep the current transmission, suspension and tyres.'
                      if self.mode.currentIndex() else
                      'Import mass, steering, engine, transmission, brakes, suspension, tyres, aero and electronics. Keep the model, lights, cameras and sound.')

  def _filter(self,text):
    words = text.lower().replace('_',' ').split()
    first = None
    for i in range(self.cars.topLevelItemCount()):
      item = self.cars.topLevelItem(i)
      item.setHidden(not all(w in item.text(0).lower() for w in words))
      if not item.isHidden() and first is None:
        first = item
    self.cars.setCurrentItem(first)
    self.next.setEnabled(first is not None)

  def _browse(self):
    folder = W.QFileDialog.getExistingDirectory(self,'Donor car or data folder',str(self.root))
    if folder:
      self.search.clear()
      self.cars.setCurrentItem(self._add(Path(folder)))
      self.next.setEnabled(True)

  def _use(self):
    item = self.cars.currentItem()
    if not item or item.isHidden():
      return
    W.QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
      self.swap = Swap(self.data,item.data(0,Qt.UserRole),bool(self.mode.currentIndex()))
    except (ValueError,OSError,carbase.BaseError,ArithmeticError) as exc:
      self.message.setText(str(exc))
      return
    finally:
      W.QApplication.restoreOverrideCursor()
    self.accept()
