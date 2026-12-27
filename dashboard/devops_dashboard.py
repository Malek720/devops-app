#!/usr/bin/env python3
"""DevOps Dashboard - a small control panel for the DevOps CI/CD project.

Starts and stops the Vagrant VM, Minikube, Jenkins, SonarQube and the
port-forwards, shows live status of every service, and runs the demo actions
(API test, traffic, scaling, self-healing, rolling restart, Jenkins build).
"""
import base64
import concurrent.futures
import datetime
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

APP_NAME = "DevOps Dashboard"
VERSION = "1.0.0"
HOME = str(Path.home())
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", f"{HOME}/.config")) / "devops-dashboard"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", f"{HOME}/.cache")) / "devops-dashboard"
HERE = Path(__file__).resolve().parent

DEFAULTS = {
    "infra_dir": f"{HOME}/devops-project/infra",
    "repo_dir": f"{HOME}/devops-project/devops-app",
    "vm_ip": "192.168.56.10",
    "minikube_args": "--driver=docker --cpus=4 --memory=6g --disk-size=40g",
    "jenkins_job": "devops-app",
    "jenkins_user": "",
    "jenkins_token": "",
    "dockerhub_user": "malek321",
    "github_url": "https://github.com/Malek720/devops-app",
    "refresh_seconds": 8,
    "keep_forwards": True,
    "traffic_rps": 4,
}

FORWARDS = [  # namespace, service, local:remote, log name
    ("devops", "svc/frontend", "8081:80", "app"),
    ("monitoring", "svc/monitoring-grafana", "3000:80", "grafana"),
    ("monitoring", "svc/monitoring-kube-prometheus-prometheus", "9090:9090", "prometheus"),
]
PF_PATTERN = "kubectl[ ].*port-forward"   # the [ ] stops pgrep from matching its own shell

# The command is assembled from $K and $PF so this script's own command line never matches
# the pattern: otherwise pkill would kill the shell running it (ssh then exits with 255).
FORWARDS_START = "K=kubectl; PF=port-forward\npkill -f '{p}' || true\nsleep 0.5\n".format(p=PF_PATTERN) + "".join(
    f"setsid nohup $K -n {ns} $PF --address 0.0.0.0 {svc} {ports} "
    f"> /tmp/pf-{name}.log 2>&1 < /dev/null &\n" for ns, svc, ports, name in FORWARDS
) + ("sleep 2\nN=$(pgrep -fc '{p}' || true)\necho \"$N of {n} port-forwards running\"\n"
     "for f in /tmp/pf-*.log; do grep -h -m1 -i error \"$f\" 2>/dev/null; done\n"
     "[ \"$N\" -ge {n} ]\n").format(p=PF_PATTERN, n=len(FORWARDS))
FORWARDS_STOP = f"pkill -f '{PF_PATTERN}' && echo 'Port-forwards stopped' || echo 'No port-forward was running'"

STATUS_SCRIPT = r"""
echo "minikube=$(minikube status --format '{{.Host}} {{.APIServer}}' 2>/dev/null | head -n1)"
echo "jenkins_svc=$(systemctl is-active jenkins 2>/dev/null)"
echo "sonar_ctr=$(docker inspect -f '{{.State.Status}}' sonarqube 2>/dev/null || echo missing)"
echo "forwards=$(pgrep -fc 'PFPAT' || true)"
echo "hpa=$(kubectl -n devops get hpa backend --request-timeout=4s -o jsonpath='{.status.currentReplicas} {.spec.minReplicas} {.spec.maxReplicas} {.status.currentMetrics[0].resource.current.averageUtilization} {.spec.metrics[0].resource.target.averageUtilization}' 2>/dev/null)"
echo "---pods---"
kubectl get pods -A --no-headers --request-timeout=5s 2>/dev/null
""".replace("PFPAT", PF_PATTERN)

def _host_env():
    """Environment for host tools (vagrant, ssh, git) without the AppImage's own library paths."""
    env = dict(os.environ)
    if env.get("APPIMAGE") or env.get("DEVOPS_DASHBOARD_APPIMAGE"):
        for k in ("PYTHONHOME", "PYTHONPATH", "PYTHONNOUSERSITE", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "SSL_CERT_FILE"):
            env.pop(k, None)
        orig = env.pop("DEVOPS_DASHBOARD_ORIG_LD_LIBRARY_PATH", None)
        if orig:
            env["LD_LIBRARY_PATH"] = orig
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


HOST_ENV = _host_env()

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\r")


# ----------------------------------------------------------------------------- helpers

class Config(dict):
    path = CONFIG_DIR / "config.json"

    def __init__(self):
        super().__init__(DEFAULTS)
        try:
            self.update(json.loads(self.path.read_text()))
        except Exception:
            pass

    def save(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self, indent=2))
        os.chmod(self.path, 0o600)


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # VM addresses: never via a proxy
INTERNET = urllib.request.build_opener()                                 # internet: respects system proxies


def http(url, method="GET", data=None, headers=None, timeout=3, auth=None, opener=None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if auth:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        req.add_header("Authorization", "Basic " + token)
    try:
        with (opener or _opener).open(req, timeout=timeout) as r:
            return r.status, r.read(262144).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(4096).decode("utf-8", "replace")
        except Exception:
            return e.code, ""
    except Exception as e:
        return 0, str(e)


def tcp_open(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ago(ts):
    s = max(0, int(time.time() - ts))
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def needs_sg(group="libvirt"):
    """True when the user was added to `group` but this login session doesn't have it yet."""
    try:
        import grp
        import pwd
        g = grp.getgrnam(group)
        if g.gr_gid in os.getgroups():
            return False
        return pwd.getpwuid(os.getuid()).pw_name in g.gr_mem and bool(shutil.which("sg"))
    except Exception:
        return False


def vagrant_argv(args):
    return ["sg", "libvirt", "-c", shlex.join(args)] if needs_sg() else list(args)


class Shell:
    """Runs commands on the host and inside the Vagrant VM (over a reused SSH connection)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._ssh = None
        self._lock = threading.Lock()

    def infra(self):
        return os.path.expanduser(self.cfg["infra_dir"])

    def repo(self):
        return os.path.expanduser(self.cfg["repo_dir"])

    def reset(self):
        with self._lock:
            self._ssh = None

    def ssh_base(self):
        with self._lock:
            if self._ssh:
                return self._ssh
            if not shutil.which("vagrant") or not shutil.which("ssh") or not os.path.isdir(self.infra()):
                return None
            try:
                out = subprocess.run(vagrant_argv(["vagrant", "ssh-config"]), cwd=self.infra(), capture_output=True,
                                     text=True, timeout=40, env=HOST_ENV).stdout
            except Exception:
                return None
            conf = {}
            for line in out.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) == 2:
                    conf.setdefault(parts[0].lower(), parts[1].strip('"'))
            if "hostname" not in conf:
                return None
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            self._ssh = [
                "ssh", "-i", conf.get("identityfile", ""), "-p", conf.get("port", "22"),
                "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=6", "-o", "BatchMode=yes",
                "-o", "IdentitiesOnly=yes", "-o", "ServerAliveInterval=15",
                "-o", "ControlMaster=auto", "-o", f"ControlPath={CACHE_DIR}/ssh-%C",
                "-o", "ControlPersist=600",
                f"{conf.get('user', 'vagrant')}@{conf['hostname']}",
            ]
            return self._ssh

    def vm_args(self, script):
        wrapped = "bash -lc " + shlex.quote(script)
        base = self.ssh_base()
        if base:
            return base + [wrapped], None
        return vagrant_argv(["vagrant", "ssh", "-c", wrapped]), self.infra()

    def run_vm(self, script, timeout=30):
        args, cwd = self.vm_args(script)
        try:
            p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=HOST_ENV)
            return p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired:
            return 124, "timed out"
        except Exception as e:
            return 1, str(e)

    def vagrant_state(self):
        if not shutil.which("vagrant"):
            return "no-vagrant"
        if not os.path.isdir(self.infra()):
            return "no-infra"
        try:
            out = subprocess.run(vagrant_argv(["vagrant", "status", "--machine-readable"]), cwd=self.infra(),
                                 capture_output=True, text=True, timeout=40, env=HOST_ENV).stdout
        except Exception:
            return "unknown"
        for line in out.splitlines():
            parts = line.split(",")
            if len(parts) >= 4 and parts[2] == "state":
                return parts[3]
        return "unknown"


# ----------------------------------------------------------------------------- background work

class JobRunner(QObject):
    """Runs one multi-step task at a time in a background thread and streams its output."""
    line = Signal(str)
    started = Signal(str)
    finished = Signal(str, bool)

    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        self._thread = None
        self._proc = None
        self._cancel = False
        self.current = ""

    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def run(self, name, steps):
        if self.busy():
            return False
        self._cancel = False
        self.current = name
        self._thread = threading.Thread(target=self._work, args=(name, steps), daemon=True)
        self._thread.start()
        return True

    def cancel(self):
        self._cancel = True
        p = self._proc
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except Exception:
                p.terminate()

    def _work(self, name, steps):
        self.started.emit(name)
        self.line.emit(f"\n━━ {name}  ·  {datetime.datetime.now():%H:%M:%S}")
        ok = True
        t0 = time.time()
        for step in steps:
            if self._cancel:
                ok = False
                break
            self.line.emit(f"▸ {step['label']}")
            if "py" in step:
                try:
                    res = step["py"](lambda s: self.line.emit("  " + s), lambda: self._cancel)
                except Exception as e:
                    self.line.emit(f"  error: {e}")
                    res = False
                if res is False and not step.get("allow_fail"):
                    ok = False
                    break
                continue
            if "host" in step:
                args, cwd = step["host"], step.get("cwd")
            else:
                args, cwd = self.shell.vm_args(step["vm"])
            env = dict(HOST_ENV, GIT_TERMINAL_PROMPT="0")
            try:
                self._proc = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                              stdin=subprocess.DEVNULL, text=True, bufsize=1, env=env,
                                              start_new_session=True)
            except Exception as e:
                self.line.emit(f"  could not start: {e}")
                ok = False
                break
            for raw in self._proc.stdout:
                text = ANSI.sub("", raw).rstrip()
                if text:
                    self.line.emit("  " + text)
            rc = self._proc.wait()
            self._proc = None
            if rc == 255 and "vm" in step:
                self.line.emit("  The SSH connection to the VM closed unexpectedly (exit code 255).")
            if rc != 0 and not step.get("allow_fail"):
                self.line.emit(f"  ✗ failed (exit code {rc})")
                ok = False
                break
        took = int(time.time() - t0)
        if self._cancel:
            self.line.emit(f"■ {name}: cancelled after {took}s")
        else:
            self.line.emit(f"{'✓' if ok else '✗'} {name}: {'done' if ok else 'failed'} in {took}s")
        self.finished.emit(name, ok)


class StatusCollector(QObject):
    updated = Signal(dict)

    def __init__(self, cfg, shell):
        super().__init__()
        self.cfg = cfg
        self.shell = shell
        self._running = False
        self._vagrant = ("unknown", 0.0)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)

    def request(self):
        if self._running:
            return
        self._running = True
        threading.Thread(target=self._collect_safe, daemon=True).start()

    def _collect_safe(self):
        try:
            self.updated.emit(self.collect())
        except Exception as e:
            self.updated.emit({"error": str(e), "time": time.time()})
        finally:
            self._running = False

    def collect(self):
        ip = self.cfg["vm_ip"]
        s = {"time": time.time()}
        urls = {
            "jenkins": f"http://{ip}:8080/login",
            "sonar": f"http://{ip}:9000/api/system/status",
            "app": f"http://{ip}:8081/",
            "api": f"http://{ip}:8081/api/items",
            "grafana": f"http://{ip}:3000/api/health",
            "prom": f"http://{ip}:9090/-/ready",
        }
        futures = {k: self.pool.submit(http, u, timeout=2.5) for k, u in urls.items()}
        vm_up = tcp_open(ip, 22, 1.5)
        s["vm_ssh"] = vm_up
        if vm_up:
            rc, out = self.shell.run_vm(STATUS_SCRIPT, timeout=25)
            s["vm_ok"] = rc == 0 or "minikube=" in out
            head, _, pods = out.partition("---pods---")
            for line in head.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    s[k.strip()] = v.strip()
            s["pods"] = []
            for line in pods.splitlines():
                f = line.split()
                if len(f) >= 6:
                    s["pods"].append({"ns": f[0], "name": f[1], "ready": f[2], "status": f[3],
                                      "restarts": " ".join(f[4:-1]), "age": f[-1]})
        else:
            state, when = self._vagrant
            if time.time() - when > 30:
                self._vagrant = (self.shell.vagrant_state(), time.time())
            s["vagrant"] = self._vagrant[0]
        for k, fut in futures.items():
            s[k] = fut.result()
        code, body = s["api"]
        if code == 200:
            try:
                s["items"] = len(json.loads(body))
            except Exception:
                pass
        if s["jenkins"][0] in (200, 403):
            base = f"http://{ip}:8080/job/{self.cfg['jenkins_job']}/lastBuild/api/json"
            tree = "?tree=number,result,building,timestamp,duration,url"
            auth = (self.cfg["jenkins_user"], self.cfg["jenkins_token"]) if self.cfg["jenkins_token"] else None
            code, body = http(base + tree, timeout=3, auth=auth)
            if code == 200:
                try:
                    s["build"] = json.loads(body)
                except Exception:
                    pass
            else:
                s["build_code"] = code
        return s


class Traffic(QObject):
    stats = Signal(int, int, float)

    def __init__(self):
        super().__init__()
        self._run = False
        self.ok = self.err = 0
        self.avg_ms = 0.0

    def running(self):
        return self._run

    def start(self, url, rps):
        if self._run:
            return
        self._run = True
        self.ok = self.err = 0
        self.avg_ms = 0.0
        threading.Thread(target=self._loop, args=(url, max(1, rps)), daemon=True).start()

    def stop(self):
        self._run = False

    def _loop(self, url, rps):
        last = 0.0
        while self._run:
            t0 = time.time()
            code, _ = http(url, timeout=3)
            dt = (time.time() - t0) * 1000
            if code == 200:
                self.ok += 1
                self.avg_ms = dt if self.avg_ms == 0 else self.avg_ms * 0.9 + dt * 0.1
            else:
                self.err += 1
            if time.time() - last > 0.4:
                self.stats.emit(self.ok, self.err, self.avg_ms)
                last = time.time()
            time.sleep(max(0.0, 1.0 / rps - (time.time() - t0)))
        self.stats.emit(self.ok, self.err, self.avg_ms)


# ----------------------------------------------------------------------------- UI pieces

class _UiCall(QObject):
    """Emitting from any thread runs the function on the UI thread (queued signal)."""
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(lambda fn: fn())


_ui = None


def on_ui(fn):
    """Run fn on the UI thread. Safe to call from background threads."""
    _ui.call.emit(fn)


def init_ui_calls():
    global _ui
    if _ui is None:
        _ui = _UiCall()


def repolish(w):
    w.style().unpolish(w)
    w.style().polish(w)


def button(text, slot=None, kind=None, tip=None):
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    if kind:
        b.setProperty("kind", kind)
    if slot:
        b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


def label(text="", name=None, wrap=False):
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


DOT_COLORS = {"ok": "#3fb950", "warn": "#d29922", "bad": "#f85149", "busy": "#4c7dff", "off": "#4a5162", "unknown": "#4a5162"}


class Dot(QWidget):
    def __init__(self, size=10):
        super().__init__()
        self.setFixedSize(size + 2, size + 2)
        self._size = size
        self._color = QColor(DOT_COLORS["unknown"])

    def set_level(self, level):
        self._color = QColor(DOT_COLORS.get(level, DOT_COLORS["unknown"]))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(1, 1, self._size, self._size)


class Pill(QLabel):
    def __init__(self, text="…"):
        super().__init__(text)
        self.setObjectName("pill")
        self.setAlignment(Qt.AlignCenter)
        self.set_level("unknown", text)

    def set_level(self, level, text):
        self.setText(text)
        self.setProperty("level", level)
        repolish(self)


class Card(QFrame):
    def __init__(self, title, subtitle=""):
        super().__init__()
        self.setObjectName("card")
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(18, 16, 18, 16)
        self.v.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.dot = Dot()
        self.title = label(title, "cardTitle")
        top.addWidget(self.dot)
        top.addWidget(self.title)
        top.addStretch(1)
        self.pill = Pill()
        top.addWidget(self.pill)
        self.v.addLayout(top)
        if subtitle:
            self.v.addWidget(label(subtitle, "muted", wrap=True))
        self.detail = label("Checking…", "detail", wrap=True)
        self.detail.setMinimumHeight(36)
        self.detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.v.addWidget(self.detail)
        self.v.addStretch(1)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(8)
        self.v.addLayout(self.buttons)

    def add(self, text, slot, kind=None, tip=None):
        b = button(text, slot, kind, tip)
        self.buttons.addWidget(b)
        return b

    def set_state(self, level, text, detail):
        self.dot.set_level(level)
        self.pill.set_level(level, text)
        self.detail.setText(detail)


class Panel(QFrame):
    """A titled card used on the Demo page."""

    def __init__(self, title, text):
        super().__init__()
        self.setObjectName("card")
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(20, 18, 20, 18)
        self.v.setSpacing(10)
        self.v.addWidget(label(title, "cardTitle"))
        self.v.addWidget(label(text, "muted", wrap=True))
        self.result = label("", "detail", wrap=True)
        self.result.setTextInteractionFlags(Qt.TextSelectableByMouse)

    def row(self, *widgets, stretch=True):
        h = QHBoxLayout()
        h.setSpacing(8)
        for w in widgets:
            h.addWidget(w)
        if stretch:
            h.addStretch(1)
        self.v.addLayout(h)
        return h

    def finish(self):
        self.v.addWidget(self.result)
        self.v.addStretch(1)


def page_header(title, subtitle):
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(4)
    v.addWidget(label(title, "h1"))
    v.addWidget(label(subtitle, "muted", wrap=True))
    return w


def scroll(widget):
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setWidget(widget)
    return sa


# ----------------------------------------------------------------------------- main window

class MainWindow(QMainWindow):
    def __init__(self, cfg, preview=False):
        super().__init__()
        init_ui_calls()
        self.cfg = cfg
        self.preview = preview
        self.shell = Shell(cfg)
        self.runner = JobRunner(self.shell)
        self.collector = StatusCollector(cfg, self.shell)
        self.traffic = Traffic()
        self.status = {}
        self.forwards_wanted = None
        self._last_auto_pf = 0.0
        self.github_url = self._github_url()

        self.setWindowTitle(APP_NAME)
        self.resize(1240, 820)
        self.setMinimumSize(1000, 660)
        icon = HERE / "devops-dashboard.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))

        root = QWidget()
        root.setObjectName("root")
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self._sidebar())

        right = QWidget()
        right.setObjectName("content")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._overview_page())
        self.stack.addWidget(self._demo_page())
        self.stack.addWidget(self._pods_page())
        self.stack.addWidget(self._settings_page())
        self.split = QSplitter(Qt.Vertical)
        self.split.addWidget(self.stack)
        self.split.addWidget(self._log_panel())
        self.split.setStretchFactor(0, 4)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([600, 190])
        self.split.setHandleWidth(1)
        rv.addWidget(self.split, 1)
        rv.addWidget(self._bottom_bar())
        h.addWidget(right, 1)
        self.setCentralWidget(root)

        self.runner.line.connect(self.log)
        self.runner.started.connect(self._job_started)
        self.runner.finished.connect(self._job_finished)
        self.collector.updated.connect(self.apply_status)
        self.traffic.stats.connect(self._traffic_stats)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        if preview:
            self.apply_status(preview_status())
            for ln in PREVIEW_LOG:
                self.log(ln)
        else:
            self.timer.start(max(3, int(cfg["refresh_seconds"])) * 1000)
            QTimer.singleShot(200, self.refresh)
            self.log(f"{APP_NAME} {VERSION} · VM {cfg['vm_ip']} · infra {self.shell.infra()}")
            self._check_tools(initial=True)

    # ---------------------------------------------------------------- layout builders
    def _sidebar(self):
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(220)
        v = QVBoxLayout(side)
        v.setContentsMargins(0, 22, 0, 18)
        v.setSpacing(0)
        brand = QHBoxLayout()
        brand.setContentsMargins(22, 0, 22, 0)
        logo = QLabel()
        icon = HERE / "devops-dashboard.png"
        if icon.exists():
            logo.setPixmap(QIcon(str(icon)).pixmap(28, 28))
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(label("DevOps", "brand"))
        names.addWidget(label("Dashboard", "brandSub"))
        brand.addLayout(names)
        brand.addStretch(1)
        v.addLayout(brand)
        v.addSpacing(26)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        for name in ("Overview", "Demo", "Pods", "Settings"):
            QListWidgetItem(name, self.nav)
        self.nav.setCurrentRow(0)
        self.nav.currentRowChanged.connect(lambda i: self.stack.setCurrentIndex(i))
        self.nav.setFocusPolicy(Qt.NoFocus)
        v.addWidget(self.nav, 1)
        foot = QVBoxLayout()
        foot.setContentsMargins(22, 0, 22, 0)
        foot.setSpacing(6)
        self.side_health = QHBoxLayout()
        self.side_dot = Dot(8)
        self.side_text = label("Checking…", "muted")
        self.side_health.addWidget(self.side_dot)
        self.side_health.addWidget(self.side_text)
        self.side_health.addStretch(1)
        foot.addLayout(self.side_health)
        foot.addWidget(label(f"{self.cfg['vm_ip']} · v{VERSION}", "faint"))
        v.addLayout(foot)
        return side

    def _overview_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(32, 28, 32, 20)
        v.setSpacing(18)
        top = QHBoxLayout()
        top.addWidget(page_header("Overview", "Every part of the project at a glance. Start what you need, open any service in one click."), 1)
        top.addWidget(button("Refresh", self.refresh_soon, tip="Check every service now"), 0, Qt.AlignTop)
        top.addWidget(button("Stop everything", self.stop_all, tip="Port-forwards, Minikube, then the VM"), 0, Qt.AlignTop)
        self.start_all_btn = button("Start everything", self.start_all, "primary",
                                    "VM → Minikube → SonarQube → Jenkins → pods ready → port-forwards")
        top.addWidget(self.start_all_btn, 0, Qt.AlignTop)
        v.addLayout(top)
        self.summary = label("Checking services…", "muted")
        v.addWidget(self.summary)

        grid = QGridLayout()
        grid.setSpacing(14)
        self.cards = {}
        ip = self.cfg["vm_ip"]

        c = self.cards["vm"] = Card("Virtual machine", "Ubuntu 24.04 · Vagrant + libvirt")
        c.add("Start", self.start_vm)
        c.add("Stop", self.stop_vm)
        c = self.cards["minikube"] = Card("Minikube", "Kubernetes cluster in the VM")
        c.add("Start", self.start_minikube)
        c.add("Stop", self.stop_minikube)
        c = self.cards["jenkins"] = Card("Jenkins", f"CI/CD · {ip}:8080")
        c.add("Start", lambda: self.vm_job("Start Jenkins", "sudo systemctl start jenkins && systemctl is-active jenkins"))
        c.add("Stop", lambda: self.vm_job("Stop Jenkins", "sudo systemctl stop jenkins && echo stopped"))
        c.add("Open", lambda: self.open(f"http://{ip}:8080/job/{self.cfg['jenkins_job']}/"))
        c = self.cards["sonar"] = Card("SonarQube", f"Code quality · {ip}:9000")
        c.add("Start", lambda: self.vm_job("Start SonarQube", "docker start sonarqube"))
        c.add("Stop", lambda: self.vm_job("Stop SonarQube", "docker stop sonarqube"))
        c.add("Open", lambda: self.open(f"http://{ip}:9000/dashboard?id=devops-backend"))
        c = self.cards["app"] = Card("Application", f"Angular + Spring + MySQL · {ip}:8081")
        c.add("Test API", self.test_api)
        c.add("Open", lambda: self.open(f"http://{ip}:8081"))
        c = self.cards["prom"] = Card("Prometheus", f"Metrics · {ip}:9090")
        c.add("Targets", lambda: self.open(f"http://{ip}:9090/targets"))
        c.add("Open", lambda: self.open(f"http://{ip}:9090"))
        c = self.cards["grafana"] = Card("Grafana", f"Dashboards · {ip}:3000")
        c.add("JVM", lambda: self.open(f"http://{ip}:3000/d/jvm-micrometer"))
        c.add("Open", lambda: self.open(f"http://{ip}:3000/dashboards"))
        c = self.cards["forwards"] = Card("Port-forwards", "App 8081 · Grafana 3000 · Prometheus 9090")
        c.add("Start", self.start_forwards)
        c.add("Stop", self.stop_forwards)
        order = ["vm", "minikube", "jenkins", "sonar", "app", "prom", "grafana", "forwards"]
        for i, k in enumerate(order):
            grid.addWidget(self.cards[k], i // 4, i % 4)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        v.addLayout(grid)

        pipe = QFrame()
        pipe.setObjectName("card")
        ph = QHBoxLayout(pipe)
        ph.setContentsMargins(20, 16, 20, 16)
        ph.setSpacing(16)
        self.pipe_dot = Dot(12)
        ph.addWidget(self.pipe_dot)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label("Latest pipeline run", "cardTitle"))
        self.pipe_text = label("Waiting for Jenkins…", "detail", wrap=True)
        col.addWidget(self.pipe_text)
        ph.addLayout(col, 1)
        ph.addWidget(button("Run build", self.trigger_build, tip="Needs your Jenkins user and API token in Settings"))
        ph.addWidget(button("Open build", self.open_last_build))
        v.addWidget(pipe)
        v.addStretch(1)
        return scroll(page)

    def _demo_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(32, 28, 32, 24)
        v.setSpacing(18)
        v.addWidget(page_header("Demo", "One-click versions of the commands from the demo script. Results appear here and in the activity log."))
        grid = QGridLayout()
        grid.setSpacing(14)

        p = Panel("Test the API", "Saves an item through nginx → Spring Boot → MySQL, then reads every item back.")
        p.row(button("Add test item", self.test_api, "primary"), button("List items", self.list_items))
        p.finish()
        self.api_panel = p
        grid.addWidget(p, 0, 0)

        p = Panel("Traffic generator", "Sends GET /api/items continuously so the Grafana and Prometheus graphs move.")
        self.rps = QSpinBox()
        self.rps.setRange(1, 30)
        self.rps.setValue(int(self.cfg.get("traffic_rps", 4)))
        self.rps.setSuffix("  req/s")
        self.traffic_btn = button("Start traffic", self.toggle_traffic, "primary")
        p.row(self.rps, self.traffic_btn)
        p.finish()
        p.result.setText("Stopped")
        self.traffic_panel = p
        grid.addWidget(p, 0, 1)

        p = Panel("Scaling", "Change the number of frontend pods. The backend scales itself with its autoscaler (HPA).")
        self.replicas = QSpinBox()
        self.replicas.setRange(1, 6)
        self.replicas.setValue(2)
        self.replicas.setSuffix("  frontend pods")
        p.row(self.replicas, button("Apply", self.scale_frontend, "primary"), button("Reset to 2", lambda: (self.replicas.setValue(2), self.scale_frontend())))
        p.finish()
        self.scale_panel = p
        grid.addWidget(p, 1, 0)

        p = Panel("Self-healing", "Deletes every frontend pod. Kubernetes notices and recreates them within seconds.")
        p.row(button("Delete frontend pods", self.self_heal, "danger"), button("Watch in Pods", lambda: self.nav.setCurrentRow(2)))
        p.finish()
        grid.addWidget(p, 1, 1)

        p = Panel("Rolling update", "Restarts the backend pod by pod: new pods must pass their health checks before old ones stop.")
        p.row(button("Restart backend", self.rolling_restart, "primary"))
        p.finish()
        grid.addWidget(p, 2, 0)

        p = Panel("CI/CD pipeline", "Push a small visible change (the page title) and let Jenkins build, analyse, push and deploy it.")
        p.row(button("Push demo change", self.push_demo_change, "primary"), button("Run Jenkins build", self.trigger_build))
        p.finish()
        self.cicd_panel = p
        grid.addWidget(p, 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        v.addLayout(grid)

        links = QFrame()
        links.setObjectName("card")
        lh = QHBoxLayout(links)
        lh.setContentsMargins(20, 14, 20, 14)
        lh.setSpacing(8)
        lh.addWidget(label("Open", "cardTitle"))
        lh.addSpacing(6)
        ip = self.cfg["vm_ip"]
        for text, url in [
            ("GitHub", lambda: self.github_url),
            ("Jenkins", lambda: f"http://{ip}:8080/job/{self.cfg['jenkins_job']}/"),
            ("SonarQube", lambda: f"http://{ip}:9000/dashboard?id=devops-backend"),
            ("Docker Hub", lambda: f"https://hub.docker.com/repositories/{self.cfg['dockerhub_user']}"),
            ("App", lambda: f"http://{ip}:8081"),
            ("Grafana", lambda: f"http://{ip}:3000/dashboards"),
            ("Prometheus", lambda: f"http://{ip}:9090"),
        ]:
            lh.addWidget(button(text, lambda _=False, u=url: self.open(u())))
        lh.addStretch(1)
        v.addWidget(links)
        v.addStretch(1)
        return scroll(page)

    def _pods_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(32, 28, 32, 20)
        v.setSpacing(14)
        top = QHBoxLayout()
        top.addWidget(page_header("Pods", "Live view of every pod in the cluster. Refreshes with the status checks."), 1)
        self.ns_filter = QComboBox()
        self.ns_filter.addItems(["devops", "monitoring", "all namespaces"])
        self.ns_filter.currentIndexChanged.connect(lambda _: self._fill_pods())
        top.addWidget(self.ns_filter, 0, Qt.AlignTop)
        top.addWidget(button("Refresh", self.refresh_soon), 0, Qt.AlignTop)
        v.addLayout(top)
        self.hpa_label = label("Backend autoscaler: —", "detail")
        v.addWidget(self.hpa_label)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Namespace", "Pod", "Ready", "Status", "Restarts", "Age"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.verticalHeader().setDefaultSectionSize(34)
        v.addWidget(self.table, 1)
        return page

    def _settings_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(32, 28, 32, 24)
        v.setSpacing(18)
        v.addWidget(page_header("Settings", f"Saved to {Config.path}"))
        card = QFrame()
        card.setObjectName("card")
        form = QFormLayout(card)
        form.setContentsMargins(22, 20, 22, 20)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.fields = {}

        def path_row(key):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            e = QLineEdit(self.cfg[key])
            self.fields[key] = e
            h.addWidget(e, 1)
            h.addWidget(button("Browse", lambda: self._browse(e)))
            return w

        def text(key, secret=False, placeholder=""):
            e = QLineEdit(str(self.cfg[key]))
            if secret:
                e.setEchoMode(QLineEdit.Password)
            e.setPlaceholderText(placeholder)
            self.fields[key] = e
            return e

        form.addRow("Vagrant folder", path_row("infra_dir"))
        form.addRow("Git repository", path_row("repo_dir"))
        form.addRow("VM IP address", text("vm_ip"))
        form.addRow("Minikube start flags", text("minikube_args"))
        form.addRow("Jenkins job", text("jenkins_job"))
        form.addRow("Jenkins user", text("jenkins_user", placeholder="your Jenkins login"))
        form.addRow("Jenkins API token", text("jenkins_token", True, "Jenkins → your name → Security → API Token → Add new token"))
        form.addRow("Docker Hub user", text("dockerhub_user"))
        form.addRow("GitHub URL", text("github_url"))
        self.refresh_spin = QSpinBox()
        self.refresh_spin.setRange(3, 120)
        self.refresh_spin.setValue(int(self.cfg["refresh_seconds"]))
        self.refresh_spin.setSuffix("  seconds")
        form.addRow("Status refresh", self.refresh_spin)
        self.keep_pf = QCheckBox("Reconnect port-forwards automatically after a deploy")
        self.keep_pf.setChecked(bool(self.cfg["keep_forwards"]))
        form.addRow("", self.keep_pf)
        v.addWidget(card)
        row = QHBoxLayout()
        row.addWidget(button("Save", self.save_settings, "primary"))
        row.addWidget(button("Test VM connection", self.test_connection))
        row.addWidget(button("Check tools", lambda: self._check_tools(False)))
        row.addWidget(button("Restore defaults", self.restore_defaults))
        row.addStretch(1)
        v.addLayout(row)
        self.tools_label = label("", "muted", wrap=True)
        v.addWidget(self.tools_label)
        v.addStretch(1)
        return scroll(page)

    def _log_panel(self):
        panel = QFrame()
        panel.setObjectName("logPanel")
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(32, 10, 24, 8)
        head.addWidget(label("Activity", "logTitle"))
        head.addStretch(1)
        head.addWidget(button("Copy", self._copy_log, "flat"))
        head.addWidget(button("Clear", lambda: self.logview.clear(), "flat"))
        v.addLayout(head)
        self.logview = QPlainTextEdit()
        self.logview.setObjectName("log")
        self.logview.setReadOnly(True)
        self.logview.setMaximumBlockCount(6000)
        self.logview.setLineWrapMode(QPlainTextEdit.NoWrap)
        v.addWidget(self.logview, 1)
        return panel

    def _bottom_bar(self):
        bar = QFrame()
        bar.setObjectName("bottomBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(32, 7, 24, 7)
        h.setSpacing(10)
        self.job_dot = Dot(8)
        self.job_dot.set_level("off")
        self.job_label = label("Idle", "muted")
        h.addWidget(self.job_dot)
        h.addWidget(self.job_label)
        h.addStretch(1)
        self.checked_label = label("", "faint")
        h.addWidget(self.checked_label)
        self.cancel_btn = button("Cancel task", self.runner.cancel, "flat")
        self.cancel_btn.hide()
        h.addWidget(self.cancel_btn)
        return bar

    # ---------------------------------------------------------------- generic helpers
    def log(self, text):
        self.logview.appendPlainText(text)
        self.logview.moveCursor(QTextCursor.End)

    def _copy_log(self):
        QApplication.clipboard().setText(self.logview.toPlainText())

    def open(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def _github_url(self):
        try:
            url = subprocess.run(["git", "-C", os.path.expanduser(self.cfg["repo_dir"]), "remote", "get-url", "origin"],
                                 capture_output=True, text=True, timeout=5, env=HOST_ENV).stdout.strip()
            if url.startswith("git@github.com:"):
                url = "https://github.com/" + url.split(":", 1)[1]
            if url.endswith(".git"):
                url = url[:-4]
            if url.startswith("http"):
                return url
        except Exception:
            pass
        return self.cfg["github_url"]

    def _browse(self, edit):
        d = QFileDialog.getExistingDirectory(self, "Choose folder", os.path.expanduser(edit.text()))
        if d:
            edit.setText(d)

    def run(self, name, steps, quiet=False):
        if self.preview:
            self.log(f"(preview) {name}")
            return False
        if not self.runner.run(name, steps):
            if not quiet:
                QMessageBox.information(self, APP_NAME, f"Please wait: “{self.runner.current}” is still running.\n\nYou can cancel it from the bottom bar.")
            return False
        return True

    def vm_job(self, name, script, after=None):
        return self.run(name, [{"label": name, "vm": script}])

    def confirm(self, title, text):
        return QMessageBox.question(self, title, text, QMessageBox.Yes | QMessageBox.Cancel) == QMessageBox.Yes

    def _job_started(self, name):
        self.job_dot.set_level("busy")
        self.job_label.setText(f"Running: {name}")
        self.cancel_btn.show()

    def _job_finished(self, name, ok):
        self.job_dot.set_level("ok" if ok else "bad")
        self.job_label.setText(f"{name}: {'done' if ok else 'failed, see Activity'}")
        self.cancel_btn.hide()
        self.refresh_soon()

    def refresh(self):
        if not self.preview:
            self.collector.request()

    def refresh_soon(self, *_):
        for ms in (300, 3000, 7000):
            QTimer.singleShot(ms, self.refresh)

    def _check_tools(self, initial=False):
        found = {t: shutil.which(t) for t in ("vagrant", "ssh", "git", "virsh")}
        missing = [t for t, p in found.items() if not p and t != "virsh"]
        infra_ok = os.path.isfile(os.path.join(self.shell.infra(), "Vagrantfile"))
        repo_ok = os.path.isdir(os.path.join(self.shell.repo(), ".git"))
        parts = [f"{t}: {'found' if p else 'missing'}" for t, p in found.items()]
        parts.append(f"Vagrantfile: {'found' if infra_ok else 'not found in ' + self.shell.infra()}")
        parts.append(f"git repo: {'found' if repo_ok else 'not found in ' + self.shell.repo()}")
        msg = " · ".join(parts)
        self.tools_label.setText(msg)
        if not initial or missing or not infra_ok or not repo_ok:
            self.log("Tools: " + msg)

    # ---------------------------------------------------------------- status → UI
    def apply_status(self, s):
        self.status = s
        if "error" in s:
            self.log(f"Status check failed: {s['error']}")
            return
        ip = self.cfg["vm_ip"]
        vm = s.get("vm_ssh")
        mk = s.get("minikube", "").split()
        mk_host = mk[0] if mk else ""
        mk_api = mk[1] if len(mk) > 1 else ""
        k8s_up = vm and mk_host == "Running" and mk_api == "Running"
        pods = s.get("pods", [])
        levels = {}

        def setc(key, level, text, detail):
            levels[key] = level
            self.cards[key].set_state(level, text, detail)

        # VM
        if vm:
            setc("vm", "ok", "Running", f"Reachable at {ip}")
        else:
            state = s.get("vagrant", "unknown")
            texts = {"shutoff": ("off", "Stopped", "Start it to bring everything up."),
                     "poweroff": ("off", "Stopped", "Start it to bring everything up."),
                     "not_created": ("off", "Not created", "Start creates and provisions it (10–20 min)."),
                     "running": ("warn", "No network", f"Vagrant says running, but {ip}:22 does not answer yet."),
                     "preparing": ("busy", "Starting", "Booting…"),
                     "no-vagrant": ("bad", "No Vagrant", "Install vagrant and vagrant-libvirt."),
                     "no-infra": ("bad", "Folder missing", f"Set the Vagrant folder in Settings ({self.shell.infra()}).")}
            setc("vm", *texts.get(state, ("unknown", "Unknown", f"{ip} does not answer · Vagrant state: {state}")))

        # Minikube
        if not vm:
            setc("minikube", "off", "VM off", "Starts after the VM.")
        elif k8s_up:
            ns = {}
            for p in pods:
                ns[p["ns"]] = ns.get(p["ns"], 0) + 1
            setc("minikube", "ok", "Running", f"{len(pods)} pods · {len(ns)} namespaces")
        elif mk_host in ("Stopped", ""):
            setc("minikube", "off", "Stopped", "Start it before deploying or demoing.")
        else:
            setc("minikube", "warn", mk_host or "Unknown", f"Host {mk_host or '?'} · API server {mk_api or '?'}")

        # Jenkins
        jcode = s.get("jenkins", (0, ""))[0]
        build = s.get("build")
        if jcode in (200, 403):
            detail = "Online"
            if build:
                detail = f"Build #{build.get('number')} · {self._build_result(build)}"
            elif s.get("build_code") in (401, 403):
                detail = "Add your Jenkins API token in Settings to see builds."
            setc("jenkins", "ok", "Online", detail)
        elif jcode == 503:
            setc("jenkins", "busy", "Starting", "Jenkins is starting up…")
        elif vm:
            svc = self._vm_value(s, "jenkins_svc")
            if svc == "active" or svc == "activating":
                setc("jenkins", "busy", "Starting", "Service active, web UI not ready yet.")
            else:
                setc("jenkins", "off", "Stopped", f"Service: {svc or 'unknown'}")
        else:
            setc("jenkins", "off", "VM off", "Runs inside the VM.")

        # SonarQube
        scode, sbody = s.get("sonar", (0, ""))
        if scode == 200 and '"UP"' in sbody:
            setc("sonar", "ok", "Online", "Ready for analysis")
        elif scode == 200:
            m = re.search(r'"status"\s*:\s*"(\w+)"', sbody)
            setc("sonar", "busy", "Starting", f"Status {m.group(1) if m else '…'} (takes 1–2 min)")
        elif vm:
            c = self._vm_value(s, "sonar_ctr")
            if c == "running":
                setc("sonar", "busy", "Starting", "Container running, web UI not ready yet.")
            elif c == "missing":
                setc("sonar", "bad", "Missing", "No container named sonarqube: recreate it (guide, Step 5).")
            else:
                setc("sonar", "off", "Stopped", f"Container: {c or 'unknown'}")
        else:
            setc("sonar", "off", "VM off", "Runs inside the VM.")

        # Application
        dev = [p for p in pods if p["ns"] == "devops"]
        ready = sum(1 for p in dev if self._ready(p))
        acode = s.get("app", (0, ""))[0]
        items = s.get("items")
        pod_txt = f"{ready}/{len(dev)} pods ready" if dev else "No pods"
        if acode == 200:
            extra = f" · {items} items in MySQL" if items is not None else ""
            setc("app", "ok" if ready == len(dev) or not dev else "warn", "Online", pod_txt + extra)
        elif k8s_up and dev and ready == len(dev):
            setc("app", "warn", "No forward", pod_txt + " · start port-forwards to open it")
        elif k8s_up and dev:
            setc("app", "busy", "Starting", pod_txt)
        elif k8s_up:
            setc("app", "warn", "Not deployed", "Run the Jenkins pipeline to deploy it.")
        else:
            setc("app", "off", "Offline", "Needs Minikube.")

        # Prometheus / Grafana
        mon = [p for p in pods if p["ns"] == "monitoring"]
        mready = sum(1 for p in mon if self._ready(p))
        for key, probe, name in (("prom", "prom", "Prometheus"), ("grafana", "grafana", "Grafana")):
            code = s.get(probe, (0, ""))[0]
            if code == 200:
                setc(key, "ok", "Online", f"Monitoring pods {mready}/{len(mon)} ready")
            elif k8s_up and mon and mready == len(mon):
                setc(key, "warn", "No forward", "Pods ready · start port-forwards to open it")
            elif k8s_up and mon:
                setc(key, "busy", "Starting", f"Monitoring pods {mready}/{len(mon)} ready")
            elif k8s_up:
                setc(key, "warn", "Not installed", "Install with Helm (guide, Step 10).")
            else:
                setc(key, "off", "Offline", "Needs Minikube.")

        # Port-forwards
        try:
            nfw = int(self._vm_value(s, "forwards") or 0)
        except ValueError:
            nfw = 0
        if not vm:
            setc("forwards", "off", "Off", "Need the VM and Minikube.")
        elif nfw >= len(FORWARDS):
            setc("forwards", "ok", f"{nfw} active", "App, Grafana and Prometheus reachable from this computer")
        elif nfw > 0:
            setc("forwards", "warn", f"{nfw} of {len(FORWARDS)}", "Some forwards stopped · press Start")
        else:
            setc("forwards", "off", "Off", "Start them to open the app, Grafana and Prometheus.")
        if self.forwards_wanted is None and vm:
            self.forwards_wanted = nfw > 0
        if (k8s_up and self.cfg["keep_forwards"] and self.forwards_wanted and nfw < len(FORWARDS)
                and not self.runner.busy() and time.time() - self._last_auto_pf > 25 and not self.preview):
            self._last_auto_pf = time.time()
            self.log("Port-forwards dropped (usually because pods were replaced by a deploy): reconnecting.")
            self.run("Reconnect port-forwards", [{"label": "Restart port-forwards", "vm": FORWARDS_START}], quiet=True)

        # Summary
        good = sum(1 for lv in levels.values() if lv == "ok")
        self.summary.setText(f"{good} of {len(levels)} healthy  ·  last checked {datetime.datetime.fromtimestamp(s['time']):%H:%M:%S}")
        overall = "ok" if good == len(levels) else ("off" if good == 0 else "warn")
        self.side_dot.set_level(overall)
        self.side_text.setText({"ok": "All systems go", "off": "Everything stopped", "warn": f"{good}/{len(levels)} healthy"}[overall])
        self.checked_label.setText(f"Checked {datetime.datetime.fromtimestamp(s['time']):%H:%M:%S}")

        # Pipeline strip
        if build:
            res = self._build_result(build)
            lvl = {"SUCCESS": "ok", "FAILURE": "bad", "ABORTED": "off", "UNSTABLE": "warn"}.get(build.get("result") or "", "busy")
            self.pipe_dot.set_level(lvl)
            when = ago(build.get("timestamp", 0) / 1000) if build.get("timestamp") else ""
            dur = f" · took {int(build.get('duration', 0) / 1000) // 60} min {int(build.get('duration', 0) / 1000) % 60}s" if build.get("duration") else ""
            self.pipe_text.setText(f"#{build.get('number')}  {res}  ·  started {when}{dur}")
            self.cicd_panel.result.setText(f"Latest build: #{build.get('number')} {res} ({when})")
        elif jcode in (200, 403):
            self.pipe_dot.set_level("unknown")
            self.pipe_text.setText("Add your Jenkins user and API token in Settings to show build results here.")
        else:
            self.pipe_dot.set_level("off")
            self.pipe_text.setText("Jenkins is not reachable.")

        # HPA + pods
        hpa = self._vm_value(s, "hpa").split()
        if len(hpa) >= 3:
            cpu = f" · CPU {hpa[3]}% of {hpa[4]}% target" if len(hpa) >= 5 else ""
            text = f"Backend autoscaler: {hpa[0]} pods (min {hpa[1]}, max {hpa[2]}){cpu}"
        else:
            text = "Backend autoscaler: not available"
        self.hpa_label.setText(text)
        self.scale_panel.result.setText(text)
        self._fill_pods()

    def _vm_value(self, s, key):
        v = s.get(key, "")
        return v if isinstance(v, str) else ""

    @staticmethod
    def _ready(p):
        try:
            a, b = p["ready"].split("/")
            return p["status"] == "Running" and a == b
        except ValueError:
            return False

    @staticmethod
    def _build_result(b):
        if b.get("building"):
            return "RUNNING"
        return b.get("result") or "RUNNING"

    def _fill_pods(self):
        pods = self.status.get("pods", []) if self.status else []
        f = self.ns_filter.currentText()
        if f != "all namespaces":
            pods = [p for p in pods if p["ns"] == f]
        self.table.setRowCount(len(pods))
        colors = {"Running": "#56d364", "Completed": "#8b93a7", "Pending": "#e3b341", "ContainerCreating": "#e3b341",
                  "Terminating": "#e3b341", "PodInitializing": "#e3b341"}
        for r, p in enumerate(pods):
            vals = [p["ns"], p["name"], p["ready"], p["status"], p["restarts"], p["age"]]
            for c, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c == 3:
                    col = "#56d364" if self._ready(p) else colors.get(val, "#ff7b72")
                    it.setForeground(QColor(col))
                elif c == 0:
                    it.setForeground(QColor("#8b93a7"))
                self.table.setItem(r, c, it)

    # ---------------------------------------------------------------- service actions
    def _wait_vm(self, log, cancelled):
        ip = self.cfg["vm_ip"]
        self.shell.reset()
        for _ in range(80):
            if cancelled():
                return False
            if tcp_open(ip, 22, 2) and self.shell.ssh_base():
                log(f"VM reachable at {ip}")
                return True
            time.sleep(3)
        log("VM did not become reachable within 4 minutes")
        return False

    def _mk_start_script(self):
        return ("if minikube status --format '{{.Host}} {{.APIServer}}' 2>/dev/null | grep -q 'Running Running'; "
                "then echo 'Minikube is already running'; else minikube start " + self.cfg["minikube_args"] + "; fi")

    def _vagrant_up(self):
        return {"label": "vagrant up", "host": vagrant_argv(["vagrant", "up", "--provider=libvirt"]), "cwd": self.shell.infra()}

    def start_vm(self):
        self.run("Start VM", [self._vagrant_up(), {"label": "Wait for SSH", "py": self._wait_vm}])

    def stop_vm(self):
        if not self.confirm("Stop VM", "Stop Minikube and shut down the VM?\nJenkins, SonarQube and the app will go offline."):
            return
        self.forwards_wanted = False
        self.shell.reset()
        self.run("Stop VM", [
            {"label": "Stop Minikube", "vm": "minikube stop || true", "allow_fail": True},
            {"label": "vagrant halt", "host": vagrant_argv(["vagrant", "halt"]), "cwd": self.shell.infra()},
        ])

    def start_minikube(self):
        self.run("Start Minikube", [
            {"label": "minikube start", "vm": self._mk_start_script()},
            {"label": "Wait for application pods", "vm": "kubectl wait --for=condition=Ready pods --all -n devops --timeout=300s", "allow_fail": True},
        ])

    def stop_minikube(self):
        if not self.confirm("Stop Minikube", "Stop the Kubernetes cluster?\nThe app, Prometheus and Grafana will go offline."):
            return
        self.forwards_wanted = False
        self.run("Stop Minikube", [
            {"label": "Stop port-forwards", "vm": FORWARDS_STOP, "allow_fail": True},
            {"label": "minikube stop", "vm": "minikube stop"},
        ])

    def start_forwards(self):
        self.forwards_wanted = True
        self.run("Start port-forwards", [{"label": "kubectl port-forward ×3", "vm": FORWARDS_START}])

    def stop_forwards(self):
        self.forwards_wanted = False
        self.run("Stop port-forwards", [{"label": "Stop port-forwards", "vm": FORWARDS_STOP}])

    def start_all(self):
        self.forwards_wanted = True
        self.run("Start everything", [
            self._vagrant_up(),
            {"label": "Wait for SSH", "py": self._wait_vm},
            {"label": "Start Minikube", "vm": self._mk_start_script()},
            {"label": "Start SonarQube", "vm": "docker start sonarqube", "allow_fail": True},
            {"label": "Start Jenkins", "vm": "sudo systemctl start jenkins && echo 'Jenkins service active'", "allow_fail": True},
            {"label": "Wait for application pods", "vm": "kubectl wait --for=condition=Ready pods --all -n devops --timeout=300s", "allow_fail": True},
            {"label": "Wait for monitoring pods", "vm": "kubectl wait --for=condition=Ready pods --all -n monitoring --timeout=300s", "allow_fail": True},
            {"label": "Start port-forwards", "vm": FORWARDS_START},
        ])

    def stop_all(self):
        if not self.confirm("Stop everything", "Stop the port-forwards and Minikube, then shut down the VM?"):
            return
        self.forwards_wanted = False
        if self.traffic.running():
            self.toggle_traffic()
        self.shell.reset()
        self.run("Stop everything", [
            {"label": "Stop port-forwards", "vm": FORWARDS_STOP, "allow_fail": True},
            {"label": "Stop Minikube", "vm": "minikube stop", "allow_fail": True},
            {"label": "vagrant halt", "host": vagrant_argv(["vagrant", "halt"]), "cwd": self.shell.infra()},
        ])

    # ---------------------------------------------------------------- demo actions
    def _api_url(self):
        return f"http://{self.cfg['vm_ip']}:8081/api/items"

    def test_api(self):
        def work(log, cancelled):
            name = f"dashboard test {datetime.datetime.now():%H:%M:%S}"
            payload = json.dumps({"name": name}).encode()
            code, body = http(self._api_url(), "POST", payload, {"Content-Type": "application/json"}, timeout=6)
            if code == 0:
                log("Port 8081 not reachable from this computer: going through the VM instead")
                script = (f"APP=http://$(minikube ip):30080; curl -s -X POST $APP/api/items -H 'Content-Type: application/json' "
                          f"-d {shlex.quote(json.dumps({'name': name}))}; echo; curl -s $APP/api/items")
                rc, out = self.shell.run_vm(script, timeout=20)
                log(out.strip() or f"no answer (exit {rc})")
                ok = rc == 0 and name in out
                self._set_api_result(ok, f"Saved “{name}” via the VM" if ok else "API not reachable. Is the app deployed?")
                return ok
            log(f"POST /api/items → {code} {body[:200]}")
            if code not in (200, 201):
                self._set_api_result(False, f"POST failed with HTTP {code}")
                return False
            code, body = http(self._api_url(), timeout=6)
            try:
                items = json.loads(body)
            except Exception:
                items = []
            log(f"GET /api/items → {code} · {len(items)} items")
            saved = json.loads(body)[-1] if items else {}
            self._set_api_result(True, f"Saved item #{saved.get('id', '?')} “{name}” · {len(items)} items now in MySQL")
            return True
        self.run("Test API", [{"label": "POST then GET /api/items", "py": work}])

    def _set_api_result(self, ok, text):
        on_ui(lambda: self.api_panel.result.setText(("✓ " if ok else "✗ ") + text))

    def list_items(self):
        def work(log, cancelled):
            code, body = http(self._api_url(), timeout=6)
            if code != 200:
                log(f"GET /api/items → {code or 'no answer'}")
                self._set_api_result(False, "API not reachable. Start the port-forwards first.")
                return False
            items = json.loads(body)
            for it in items[-15:]:
                log(f"#{it.get('id')}  {it.get('name')}")
            self._set_api_result(True, f"{len(items)} items in MySQL (last 15 in Activity)")
            return True
        self.run("List items", [{"label": "GET /api/items", "py": work}])

    def toggle_traffic(self):
        if self.traffic.running():
            self.traffic.stop()
            self.traffic_btn.setText("Start traffic")
            self.log("Traffic generator stopped")
        else:
            if self.preview:
                return
            self.cfg["traffic_rps"] = self.rps.value()
            self.traffic.start(self._api_url(), self.rps.value())
            self.traffic_btn.setText("Stop traffic")
            self.log(f"Traffic generator: {self.rps.value()} req/s to {self._api_url()}")

    def _traffic_stats(self, ok, err, avg):
        state = "Running" if self.traffic.running() else "Stopped"
        self.traffic_panel.result.setText(f"{state} · {ok} ok · {err} errors · avg {avg:.0f} ms")

    def scale_frontend(self):
        n = self.replicas.value()
        self.vm_job(f"Scale frontend to {n}", f"kubectl -n devops scale deploy/frontend --replicas={n} && "
                    "sleep 2 && kubectl -n devops get pods -l app=frontend")
        self.refresh_soon()

    def self_heal(self):
        self.vm_job("Self-healing demo",
                    "kubectl -n devops get pods -l app=frontend --no-headers | awk '{print \"before: \" $1}'; "
                    "kubectl -n devops delete pod -l app=frontend --wait=false; sleep 3; "
                    "kubectl -n devops get pods -l app=frontend")
        self.nav.setCurrentRow(2)
        self.refresh_soon()

    def rolling_restart(self):
        self.vm_job("Rolling restart of the backend",
                    "kubectl -n devops rollout restart deploy/backend && kubectl -n devops rollout status deploy/backend --timeout=600s")
        self.refresh_soon()

    def push_demo_change(self):
        repo = self.shell.repo()
        index = Path(repo) / "frontend" / "src" / "index.html"
        if not index.exists():
            QMessageBox.warning(self, APP_NAME, f"Could not find {index}.\nCheck the Git repository folder in Settings.")
            return
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        if not self.confirm("Push demo change", f"This changes the page title to “DevOps App · {stamp}”, commits it and pushes to GitHub.\n\nJenkins will then build and deploy it automatically. Continue?"):
            return

        def edit(log, cancelled):
            text = index.read_text()
            new, n = re.subn(r"<title>.*?</title>", f"<title>DevOps App · {stamp}</title>", text, count=1, flags=re.S)
            if not n:
                log("No <title> tag found in index.html")
                return False
            index.write_text(new)
            log(f"frontend/src/index.html: title → DevOps App · {stamp}")
            return True

        self.run("Push demo change", [
            {"label": "Edit the page title", "py": edit},
            {"label": "git commit", "host": ["git", "commit", "-am", f"Demo change from dashboard ({stamp})"], "cwd": repo},
            {"label": "git push", "host": ["git", "push"], "cwd": repo},
            {"label": "Next", "py": lambda log, c: log("Jenkins picks this up within about 2 minutes. Watch the pipeline on the Overview page.")},
        ])

    def trigger_build(self):
        user, token = self.cfg["jenkins_user"], self.cfg["jenkins_token"]
        if not (user and token):
            QMessageBox.information(self, APP_NAME, "To start builds from here, add your Jenkins user and an API token in Settings.\n\n"
                                    "Create the token in Jenkins: click your name (top right) → Security → API Token → Add new token.")
            self.nav.setCurrentRow(3)
            return

        def work(log, cancelled):
            url = f"http://{self.cfg['vm_ip']}:8080/job/{self.cfg['jenkins_job']}/build"
            code, body = http(url, "POST", b"", auth=(user, token), timeout=10)
            if code in (200, 201):
                log("Build queued. It appears in Jenkins within a few seconds.")
                return True
            log(f"Jenkins answered HTTP {code or 'nothing'}: check the user, token and job name in Settings")
            return False
        self.run("Run Jenkins build", [{"label": f"Trigger {self.cfg['jenkins_job']}", "py": work}])

    def open_last_build(self):
        b = self.status.get("build") if self.status else None
        ip = self.cfg["vm_ip"]
        self.open(b["url"].replace("localhost", ip) if b and b.get("url") else f"http://{ip}:8080/job/{self.cfg['jenkins_job']}/")

    # ---------------------------------------------------------------- settings
    def save_settings(self):
        for k, e in self.fields.items():
            self.cfg[k] = e.text().strip()
        self.cfg["refresh_seconds"] = self.refresh_spin.value()
        self.cfg["keep_forwards"] = self.keep_pf.isChecked()
        self.cfg["traffic_rps"] = self.rps.value()
        self.cfg.save()
        self.shell.reset()
        self.github_url = self._github_url()
        self.timer.setInterval(self.cfg["refresh_seconds"] * 1000)
        self.log("Settings saved")
        self._check_tools(False)
        self.refresh_soon()

    def restore_defaults(self):
        if not self.confirm("Restore defaults", "Reset every setting to its default value (your Jenkins token is cleared)?"):
            return
        for k, e in self.fields.items():
            e.setText(str(DEFAULTS[k]))
        self.refresh_spin.setValue(DEFAULTS["refresh_seconds"])
        self.keep_pf.setChecked(DEFAULTS["keep_forwards"])
        self.save_settings()

    def test_connection(self):
        def work(log, cancelled):
            self.shell.reset()
            base = self.shell.ssh_base()
            log("Using " + ("Vagrant's SSH key (fast reusable connection)" if base else "vagrant ssh (slower fallback)"))
            rc, out = self.shell.run_vm("echo \"$(whoami)@$(hostname)\"; uptime -p; free -h | awk '/Mem/ {print \"memory: \" $3 \" used of \" $2}'", timeout=40)
            for ln in out.strip().splitlines():
                log(ln)
            return rc == 0
        self.run("Test VM connection", [{"label": "Connect to the VM", "py": work}])

    def closeEvent(self, e):
        self.traffic.stop()
        self.cfg["traffic_rps"] = self.rps.value()
        try:
            self.cfg.save()
        except Exception:
            pass
        super().closeEvent(e)


# ----------------------------------------------------------------------------- preview data (for screenshots)

def preview_status():
    now = time.time()
    pods = [("devops", "backend-58b9f77459-pwkps", "1/1", "Running", "0", "12m"),
            ("devops", "backend-58b9f77459-tpmnf", "1/1", "Running", "0", "12m"),
            ("devops", "frontend-797b7c4877-4l2vb", "1/1", "Running", "0", "12m"),
            ("devops", "frontend-797b7c4877-xlwjr", "1/1", "Running", "0", "12m"),
            ("devops", "mysql-65854b6789-7gkfg", "1/1", "Running", "0", "2d"),
            ("monitoring", "monitoring-grafana-6d8f9c7b5-q2kzn", "3/3", "Running", "0", "2d"),
            ("monitoring", "prometheus-monitoring-kube-prometheus-prometheus-0", "2/2", "Running", "0", "2d"),
            ("monitoring", "monitoring-kube-state-metrics-7c9d8f6b4-x8m2p", "1/1", "Running", "0", "2d"),
            ("monitoring", "monitoring-prometheus-node-exporter-k7j4h", "1/1", "Running", "0", "2d"),
            ("monitoring", "monitoring-kube-prometheus-operator-5f7b9d8c6-hm4tw", "1/1", "Running", "0", "2d")]
    return {"time": now, "vm_ssh": True, "minikube": "Running Running", "jenkins": (200, ""), "sonar": (200, '{"status":"UP"}'),
            "app": (200, ""), "api": (200, "[]"), "items": 12, "grafana": (200, ""), "prom": (200, ""), "forwards": "3",
            "hpa": "2 2 4 6 70",
            "build": {"number": 7, "result": "SUCCESS", "building": False, "timestamp": (now - 540) * 1000, "duration": 262000},
            "pods": [dict(zip(("ns", "name", "ready", "status", "restarts", "age"), p)) for p in pods]}


PREVIEW_LOG = [
    f"{APP_NAME} {VERSION} · VM 192.168.56.10",
    "", "━━ Start everything  ·  21:40:02", "▸ vagrant up",
    "  Bringing machine 'default' up with 'libvirt' provider...", "  ==> default: Machine already running.",
    "▸ Wait for SSH", "  VM reachable at 192.168.56.10", "▸ Start Minikube", "  Minikube is already running",
    "▸ Start port-forwards", "  kubectl -n devops port-forward --address 0.0.0.0 svc/frontend 8081:80",
    "✓ Start everything: done in 19s",
]


# ----------------------------------------------------------------------------- styling

STYLE = """
* { font-family: "Inter", "Cantarell", "Noto Sans", "Segoe UI", "DejaVu Sans", sans-serif; font-size: 13px; color: #e6e8ee; }
QMainWindow, #root, #content, QScrollArea, QScrollArea > QWidget > QWidget, QStackedWidget > QWidget { background: #0f1115; }
#sidebar { background: #13161c; border-right: 1px solid #222633; }
#brand { font-size: 16px; font-weight: 700; }
#brandSub { color: #8b93a7; font-size: 12px; }
#faint { color: #5f6779; font-size: 11px; }
#muted { color: #8b93a7; }
#h1 { font-size: 22px; font-weight: 700; }
#detail { color: #c7ccd8; }
#cardTitle { font-size: 14px; font-weight: 600; }
#logTitle { font-size: 12px; font-weight: 600; color: #8b93a7; letter-spacing: 0.5px; }
QListWidget#nav { background: transparent; border: none; outline: 0; padding: 0 12px; }
QListWidget#nav::item { padding: 9px 12px; border-radius: 8px; color: #a3abbd; margin: 1px 0; }
QListWidget#nav::item:selected { background: #1f2431; color: #ffffff; }
QListWidget#nav::item:hover:!selected { background: #181c25; }
#card { background: #161920; border: 1px solid #242936; border-radius: 12px; }
QPushButton { background: #1d212c; border: 1px solid #2b3140; border-radius: 8px; padding: 6px 13px; color: #dfe3ec; }
QPushButton:hover { background: #252b39; border-color: #364056; }
QPushButton:pressed { background: #2b3243; }
QPushButton:disabled { color: #59606f; background: #171a21; border-color: #222633; }
QPushButton[kind="primary"] { background: #4c7dff; border-color: #4c7dff; color: #ffffff; font-weight: 600; }
QPushButton[kind="primary"]:hover { background: #6790ff; border-color: #6790ff; }
QPushButton[kind="danger"] { background: #22161a; border-color: #4b2a31; color: #ff8f86; }
QPushButton[kind="danger"]:hover { background: #2c1a1f; }
QPushButton[kind="flat"] { background: transparent; border: none; color: #8b93a7; padding: 4px 8px; }
QPushButton[kind="flat"]:hover { color: #e6e8ee; }
#dot { border-radius: 5px; background: #4a5162; }
#dot[level="ok"] { background: #3fb950; }
#dot[level="warn"] { background: #d29922; }
#dot[level="bad"] { background: #f85149; }
#dot[level="busy"] { background: #4c7dff; }
#dot[level="off"] { background: #4a5162; }
#pill { padding: 2px 9px; border-radius: 9px; font-size: 11px; font-weight: 600; background: #222733; color: #9aa2b4; }
#pill[level="ok"] { background: #12301c; color: #56d364; }
#pill[level="warn"] { background: #33280f; color: #e3b341; }
#pill[level="bad"] { background: #3a1719; color: #ff7b72; }
#pill[level="busy"] { background: #172446; color: #7fa2ff; }
#logPanel { background: #0b0d11; border-top: 1px solid #222633; }
QPlainTextEdit#log { background: #0b0d11; border: none; padding: 0 24px 10px 30px; color: #b9c1cf;
  font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace; font-size: 12px; selection-background-color: #2a3550; }
#bottomBar { background: #13161c; border-top: 1px solid #222633; }
QLineEdit, QSpinBox, QComboBox { background: #0f1115; border: 1px solid #2b3140; border-radius: 7px; padding: 6px 9px; min-height: 18px; }
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #4c7dff; }
QComboBox QAbstractItemView { background: #161920; border: 1px solid #2b3140; selection-background-color: #1f2431; }
QCheckBox { spacing: 8px; color: #c7ccd8; }
QTableWidget { background: #161920; border: 1px solid #242936; border-radius: 12px; padding: 4px 8px; }
QTableWidget::item { padding: 0 8px; border-bottom: 1px solid #1d212b; }
QHeaderView { background: transparent; }
QHeaderView::section { background: #161920; color: #8b93a7; border: none; border-bottom: 1px solid #242936; padding: 9px 8px; font-weight: 600; }
QSplitter::handle { background: #222633; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #2a3040; border-radius: 4px; min-height: 30px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #2a3040; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { background: none; border: none; width: 0; height: 0; }
QToolTip { background: #1d212c; color: #e6e8ee; border: 1px solid #2b3140; padding: 5px 8px; }
QMessageBox { background: #161920; }
"""


def main():
    args = sys.argv[1:]
    preview = "--preview" in args
    shots = None
    if "--screenshot" in args:
        shots = args[args.index("--screenshot") + 1]
        preview = True
    QApplication.setApplicationName("devops-dashboard")
    QApplication.setApplicationDisplayName(APP_NAME)
    QApplication.setDesktopFileName("devops-dashboard")
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    icon = HERE / "devops-dashboard.png"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    win = MainWindow(Config(), preview=preview)
    win.show()
    if shots:
        os.makedirs(shots, exist_ok=True)

        def snap(i=0):
            if i < 4:
                win.nav.setCurrentRow(i)
                QTimer.singleShot(250, lambda: (win.grab().save(os.path.join(shots, f"page{i}.png")), snap(i + 1)))
            else:
                app.quit()
        QTimer.singleShot(400, snap)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
