"""Quickshell.Io shim for the standalone Qt desktop host.

MonoCore.qml uses only two Quickshell Io types:

* ``SplitParser`` — emits ``read(line)`` for each stdout/newline line.
* ``Process`` — runs a command (``command: [...]``), exposes ``running``
  and pipes stdout/stderr to parser objects.

Same QML surface as Quickshell so the shared overlay QML runs unmodified.
The only translation is the interpreter path: MonoCore and the spawner run
tiny Python snippets via ``/usr/bin/python3`` (a Linux path); on the desktop
host that becomes the Python interpreter running this app.
"""
from __future__ import annotations

import shutil
import sys

from PySide6.QtCore import QByteArray, QObject, QProcess, Property, QTimer, Signal, Slot
from PySide6.QtQml import QmlElement

QML_IMPORT_NAME = "Quickshell.Io"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
class SplitParser(QObject):
    """Line reader: QML attaches ``onRead: function(line) { ... }``."""

    read = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)

    @Slot(str)
    def feed(self, line: str) -> None:
        self.read.emit(line)


@QmlElement
class Process(QObject):
    """Async process runner with Quickshell's Process surface."""

    commandChanged = Signal()
    runningChanged = Signal()
    stdoutChanged = Signal()
    stderrChanged = Signal()
    started = Signal()
    exited = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._command: list[str] = []
        self._running = False
        self._stdout = None
        self._stderr = None
        self._out_buf = ""
        self._err_buf = ""
        self._proc = QProcess(self)
        self._proc.readyReadStandardOutput.connect(self._on_stdout)
        self._proc.readyReadStandardError.connect(self._on_stderr)
        self._proc.finished.connect(self._on_finished)
        self._proc.errorOccurred.connect(self._on_error)

    @Property("QVariantList", notify=commandChanged)
    def command(self):
        return self._command

    @command.setter
    def command(self, v):
        try:
            self._command = [str(x) for x in list(v or [])]
        except TypeError:
            self._command = []
        self.commandChanged.emit()

    @Property(QObject, notify=stdoutChanged)
    def stdout(self):
        return self._stdout

    @stdout.setter
    def stdout(self, parser):
        self._stdout = parser
        self.stdoutChanged.emit()

    @Property(QObject, notify=stderrChanged)
    def stderr(self):
        return self._stderr

    @stderr.setter
    def stderr(self, parser):
        self._stderr = parser
        self.stderrChanged.emit()

    @Property(bool, notify=runningChanged)
    def running(self):
        return self._running

    @running.setter
    def running(self, on):
        if on:
            if not self._running:
                # QML assigns properties in its own order (running may be
                # set before command/stdout); start on the next event-loop
                # turn once the object is fully initialised.
                self._out_buf = ""
                self._err_buf = ""
                self._set_running(True)
                QTimer.singleShot(0, self._start)
        elif self._running:
            if self._proc.state() != QProcess.ProcessState.NotRunning:
                self._proc.kill()
            else:
                self._set_running(False)

    # -- internals ---------------------------------------------------------
    def _split(self) -> tuple[str, list[str]]:
        args = list(self._command)
        if not args:
            return "", []
        exe = args[0]
        if exe in ("/usr/bin/python3", "python3", "python") or exe.endswith("/python3"):
            exe = sys.executable
        elif exe in ("/bin/sh", "/usr/bin/sh") and sys.platform == "win32":
            exe = shutil.which("sh") or shutil.which("bash") or "sh"
        return exe, args[1:]

    def _set_running(self, on: bool) -> None:
        if self._running != on:
            self._running = on
            self.runningChanged.emit()

    def _start(self) -> None:
        if not self._running or self._proc.state() != QProcess.ProcessState.NotRunning:
            return
        exe, args = self._split()
        if not exe:
            self._set_running(False)
            return
        self.started.emit()
        self._proc.start(exe, args)

    def _feed(self, parser, line: str) -> None:
        if parser is not None and hasattr(parser, "feed"):
            parser.feed(line)

    def _pump(self, data: QByteArray, parser, attr: str) -> None:
        chunk = bytes(data).decode("utf-8", "replace")
        buf = getattr(self, attr) + chunk
        while True:
            i = buf.find("\n")
            if i < 0:
                break
            line = buf[:i]
            if line.endswith("\r"):
                line = line[:-1]
            buf = buf[i + 1:]
            self._feed(parser, line)
        setattr(self, attr, buf)

    def _on_stdout(self) -> None:
        self._pump(self._proc.readAllStandardOutput(), self._stdout, "_out_buf")

    def _on_stderr(self) -> None:
        self._pump(self._proc.readAllStandardError(), self._stderr, "_err_buf")

    def _flush(self, parser, attr: str) -> None:
        rest = getattr(self, attr)
        setattr(self, attr, "")
        if rest:
            self._feed(parser, rest.rstrip("\r"))

    def _on_finished(self, code, _status) -> None:
        # read whatever is still buffered before closing the streams
        self._pump(self._proc.readAllStandardOutput(), self._stdout, "_out_buf")
        self._pump(self._proc.readAllStandardError(), self._stderr, "_err_buf")
        self._flush(self._stdout, "_out_buf")
        self._flush(self._stderr, "_err_buf")
        self._set_running(False)
        self.exited.emit(int(code))

    def _on_error(self, err) -> None:
        if err == QProcess.ProcessError.FailedToStart:
            self._set_running(False)
