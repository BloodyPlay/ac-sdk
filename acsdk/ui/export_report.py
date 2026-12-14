"""Summary of checks on the actual KN5 export destination."""
from PySide6 import QtWidgets
from PySide6.QtCore import Qt


class ExportReport(QtWidgets.QDialog):
  def __init__(self, parent, path, report, validation):
    super().__init__(parent)
    self.setWindowTitle('KN5 export report')
    self.resize(690, 480)
    layout = QtWidgets.QVBoxLayout(self)
    groups = {'error': [], 'warning': [], 'info': []}
    for level, text in report:
      if text not in groups[level]:
        groups[level].append(text)
    # A model can have hundreds of meshes with the same warning.
    by_message = {}
    for level, text, target in validation:
      if level in ('error', 'warning'):
        by_message.setdefault((level, text), []).append(target)
    for (level, text), targets in by_message.items():
      examples = ', '.join(targets[:4])
      if len(targets) > 4:
        examples += f' (+{len(targets) - 4} more)'
      groups[level].append(f'{text}: {examples}')
    title = QtWidgets.QLabel('KN5 exported')
    font = title.font()
    font.setBold(True)
    font.setPointSize(font.pointSize() + 3)
    title.setFont(font)
    layout.addWidget(title)
    location = QtWidgets.QLabel(str(path))
    location.setTextFormat(Qt.PlainText)
    location.setTextInteractionFlags(Qt.TextSelectableByMouse)
    location.setWordWrap(True)
    layout.addWidget(location)
    tabs = QtWidgets.QTabWidget()
    layout.addWidget(tabs)
    for level, label in [('error', 'Errors'), ('warning', 'Warnings'),
                         ('info', 'Repairs and backups')]:
      items = groups[level]
      if items:
        page = QtWidgets.QPlainTextEdit()
        page.setReadOnly(True)
        page.setPlainText('\n\n'.join(items))
        tabs.addTab(page, f'{label} ({len(items)})')
    if not groups['error'] and not groups['warning']:
      layout.insertWidget(2, QtWidgets.QLabel('No remaining problems detected by the SDK.'))
    tabs.setVisible(tabs.count() > 0)
    if not tabs.count():
      self.resize(580, 160)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok)
    buttons.accepted.connect(self.accept)
    layout.addWidget(buttons)
