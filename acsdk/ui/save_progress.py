"""Show real save stages while keeping the synchronous save/close contract."""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from PySide6 import QtCore, QtWidgets as W
from PySide6.QtCore import Qt


class SaveProgress(W.QDialog):
  def __init__(self, editor, name, caption='Saving'):
    super().__init__(editor)
    self.setWindowTitle(caption + '…')
    self.setWindowModality(Qt.ApplicationModal)
    self.setWindowFlag(Qt.WindowCloseButtonHint, False)
    self.setMinimumWidth(410)
    layout = W.QVBoxLayout(self)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(12)
    self.label = W.QLabel(caption + '…')
    self.label.setStyleSheet('font-weight: 600; font-size: 15px')
    layout.addWidget(self.label)
    target = W.QLabel(name)
    target.setTextFormat(Qt.PlainText)
    target.setWordWrap(True)
    layout.addWidget(target)
    bar = W.QProgressBar()
    bar.setRange(0, 0)
    bar.setFixedHeight(8)
    layout.addWidget(bar)
    self.elapsed = W.QLabel()
    layout.addWidget(self.elapsed)
    self.start = monotonic()
    self.pool = ThreadPoolExecutor(max_workers=1)
    self.clock = QtCore.QTimer(self, interval=200)
    self.clock.timeout.connect(self.tick)
    self.tick()
    self.clock.start()

  def tick(self):
    self.elapsed.setText(f'{monotonic() - self.start:.1f} s  ·  Please keep the editor open')

  def reject(self):
    # Esc must not dismiss a write that is still in progress.
    pass

  def run(self, label, fn, *args, **kwargs):
    self.label.setText(label + '…')
    self.label.repaint()
    future = self.pool.submit(fn, *args, **kwargs)
    # Process paint/timer events, keeping editor commands blocked by modality.
    loop = QtCore.QEventLoop()
    timer = QtCore.QTimer()
    timer.timeout.connect(lambda: loop.quit() if future.done() else None)
    if not future.done():
      timer.start(15)
      loop.exec()
      timer.stop()
    return future.result()

  def finish(self):
    self.pool.shutdown()
    self.clock.stop()
    self.hide()
    self.deleteLater()
