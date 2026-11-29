"""Save all / Save selected: replace the original files, or save into a folder (chosen here, remembered), in any format
the program can write.  Save selected can also put the chosen pictures together into ONE PDF."""
import os

from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QRadioButton, QVBoxLayout)

# every format the program can write (core.save_image): (label, value).  "pdf" = one PDF file for each picture here.
FORMATS = (("Same as the original (JPG or PNG)", "same"), ("JPG", "jpg"), ("PNG", "png"), ("WEBP", "webp"),
           ("TIFF", "tif"), ("BMP", "bmp"), ("PDF  (one PDF file for each picture)", "pdf"))


class _BaseDialog(QDialog):
    """The shared part: [replace originals | folder] + folder row + format + remember + buttons."""

    def _build_target(self, v, n_replace, n_other, folder, last_mode, replace_text):
        self._n_other = n_other
        self.rbReplace = QRadioButton(replace_text)
        self.rbFolder = QRadioButton("Save into a folder")
        self.rbReplace.setEnabled(n_replace > 0)
        self._grp = QButtonGroup(self)
        self._grp.addButton(self.rbReplace)
        self._grp.addButton(self.rbFolder)
        v.addWidget(self.rbReplace)
        if n_other:
            note = QLabel("   %d picture%s: no original file to replace (phone / clipboard, or not edited): %s go to the folder below."
                          % (n_other, "" if n_other == 1 else "s", "it goes" if n_other == 1 else "they"))
            note.setObjectName("muted")
            note.setWordWrap(True)
            v.addWidget(note)
        v.addWidget(self.rbFolder)
        row = QHBoxLayout()
        self.edDir = QLineEdit(folder or "")
        self.edDir.setPlaceholderText("Choose a folder ...")
        self.btnBrowse = QPushButton("Browse...")
        self.btnBrowse.clicked.connect(self._browse)
        row.addWidget(self.edDir, 1)
        row.addWidget(self.btnBrowse)
        v.addLayout(row)
        frow = QHBoxLayout()
        self.lblFmt = QLabel("Format")
        frow.addWidget(self.lblFmt)
        self.cbFmt = QComboBox()
        for text, val in FORMATS:
            self.cbFmt.addItem(text, val)
        frow.addWidget(self.cbFmt, 1)
        v.addLayout(frow)
        self.chkRemember = QCheckBox("Remember this folder for every save")
        self.chkRemember.setChecked(True)
        v.addWidget(self.chkRemember)
        if n_replace > 0 and last_mode != "folder":
            self.rbReplace.setChecked(True)
        else:
            self.rbFolder.setChecked(True)
        self._grp.buttonClicked.connect(lambda _b: self._sync())

    def _buttons(self, v, ok_text="Save"):
        btns = QHBoxLayout()
        btns.addStretch(1)
        ok = QPushButton(ok_text)
        ok.setProperty("accent", True)
        ok.setDefault(True)
        cancel = QPushButton("Cancel")
        ok.clicked.connect(self._accept)
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        v.addLayout(btns)

    def _separate(self):
        return True

    def _sync(self):
        sep = self._separate()
        folder_mode = self.rbFolder.isChecked()
        need_dir = sep and (folder_mode or self._n_other > 0)
        for w in (self.edDir, self.btnBrowse, self.chkRemember):
            w.setEnabled(need_dir)
        self.rbReplace.setEnabled(sep and self._n_replace > 0)
        self.rbFolder.setEnabled(sep)
        self.cbFmt.setEnabled(sep and folder_mode)
        self.lblFmt.setEnabled(sep and folder_mode)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the folder", self.edDir.text() or os.path.expanduser("~"))
        if d:
            self.edDir.setText(d)

    def _accept(self):
        sep = self._separate()
        need_dir = sep and (self.rbFolder.isChecked() or self._n_other > 0)
        d = self.edDir.text().strip()
        if need_dir:
            if not d:
                self._browse()
                d = self.edDir.text().strip()
            if not d:
                return
            try:
                os.makedirs(d, exist_ok=True)
            except OSError:
                self.edDir.setFocus()
                return
        self.accept()

    def _target(self):
        return {"mode": "replace" if self.rbReplace.isChecked() else "folder", "folder": self.edDir.text().strip(),
                "fmt": self.cbFmt.currentData() if self.rbFolder.isChecked() else "same",
                "remember": self.chkRemember.isChecked()}


class SaveAllDialog(_BaseDialog):
    """Save all: EVERY open picture (edited or not).  Replace = the edited pictures replace their original files (a picture
    that is not edited is already identical to its file, so it stays); Folder = all pictures, in any format."""

    def __init__(self, parent, n_all, n_edited, n_replace, n_other, folder, last_mode="replace"):
        super().__init__(parent)
        self.setWindowTitle("Save all")
        self.setMinimumWidth(540)
        self._n_replace = n_replace
        v = QVBoxLayout(self)
        v.setSpacing(10)
        v.addWidget(QLabel("<b>%d picture%s</b>  (%d edited)" % (n_all, "" if n_all == 1 else "s", n_edited)))
        self._build_target(v, n_replace, n_other, folder, last_mode,
                           "Replace the original files  (%d edited)  - pictures that are not edited stay as they are" % n_replace)
        self._buttons(v, "Save all")
        self._sync()

    def result_values(self):
        r = self._target()
        r["all"] = r["mode"] == "folder"           # a folder gets every picture; replace only needs the edited ones
        return r


class SaveSelectedDialog(_BaseDialog):
    """Save selected: the selected thumbnails, either separately (replace / folder, any format) or all together as ONE PDF."""

    def __init__(self, parent, n, n_replace, n_other, folder, last_mode="replace", last_how="separate"):
        super().__init__(parent)
        self.setWindowTitle("Save selected")
        self.setMinimumWidth(540)
        self._n_replace = n_replace
        v = QVBoxLayout(self)
        v.setSpacing(10)
        v.addWidget(QLabel("<b>%d selected picture%s</b>" % (n, "" if n == 1 else "s")))
        self.rbSep = QRadioButton("Save selected separately  (one file for each picture)")
        self.rbPdf = QRadioButton("Save selected all together as one PDF  (one page for each picture, thumbnail order)")
        self.rbPdf.setEnabled(n > 1)
        self._how = QButtonGroup(self)
        self._how.addButton(self.rbSep)
        self._how.addButton(self.rbPdf)
        v.addWidget(self.rbSep)
        v.addWidget(self.rbPdf)
        line = QLabel("")
        line.setFixedHeight(4)
        v.addWidget(line)
        self._build_target(v, n_replace, n_other, folder, last_mode,
                           "Replace the original files  (%d)" % n_replace)
        self._buttons(v, "Save selected")
        (self.rbPdf if (last_how == "pdf" and n > 1) else self.rbSep).setChecked(True)
        self._how.buttonClicked.connect(lambda _b: self._sync())
        self._sync()

    def _separate(self):
        return self.rbSep.isChecked()

    def result_values(self):
        r = self._target()
        r["how"] = "separate" if self.rbSep.isChecked() else "pdf"
        return r
