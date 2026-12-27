#!/usr/bin/env python3
"""DevOps Setup - guided, unattended installer for the DevOps CI/CD project (Ubuntu).

Asks for a Docker Hub username + access token, then installs and configures
everything: KVM/libvirt, Vagrant, the Ubuntu VM, Minikube, SonarQube, Jenkins
(plugins, admin, credentials, SonarQube link, pipeline job), Prometheus and
Grafana, runs the first pipeline build and installs the DevOps Dashboard.
"""
import datetime
import http.cookiejar
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import string
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QVBoxLayout, QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import devops_dashboard as dd  # noqa: E402

APP_NAME = "DevOps Setup"
VERSION = "1.0.0"
HOME = str(Path.home())
STATE_PATH = dd.CONFIG_DIR / "setup-state.json"
CRED_PATH = dd.CONFIG_DIR / "credentials.json"
DEFAULT_REPO = "https://github.com/Malek720/devops-app"
JOB = "devops-app"
PLUGINS = ("configuration-as-code job-dsl workflow-aggregator git credentials-binding timestamper "
           "sonar pipeline-graph-view pipeline-stage-view")


# ----------------------------------------------------------------------------- state

class State(dict):
    """Inputs, generated secrets and finished steps. Kept between runs so a failed install resumes."""

    def __init__(self):
        super().__init__(inputs={}, secrets={}, results={}, done=[])
        try:
            self.update(json.loads(STATE_PATH.read_text()))
        except Exception:
            pass

    def save(self):
        dd.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(self, indent=2))
        os.chmod(STATE_PATH, 0o600)

    def secret(self, key):
        if not self["secrets"].get(key):
            self["secrets"][key] = gen_password()
            self.save()
        return self["secrets"][key]

    def mark(self, step_id):
        if step_id not in self["done"]:
            self["done"].append(step_id)
            self.save()


def gen_password(n=20):
    """Letters, digits and dashes: meets SonarQube's rules and is safe in YAML, JSON and shells."""
    alphabet = string.ascii_letters + string.digits
    while True:
        core = "".join(secrets.choice(alphabet) for _ in range(n))
        pw = f"{core[:6]}-{core[6:13]}-{core[13:]}"
        if any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw):
            return pw


# ----------------------------------------------------------------------------- computer checks

def meminfo_gb():
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / 1024 / 1024
    except Exception:
        pass
    return 0.0


def plan_resources(ram_gb, cores):
    """VM and Minikube sizes that fit this computer."""
    if ram_gb >= 15.5:
        vm = {"memory": 10240, "cpus": min(6, max(4, cores - 2))}
        mk = "--driver=docker --cpus=4 --memory=6g --disk-size=40g"
    elif ram_gb >= 11.5:
        vm = {"memory": 8192, "cpus": min(4, max(3, cores - 2))}
        mk = "--driver=docker --cpus=2 --memory=4608m --disk-size=40g"
    else:
        vm = {"memory": 6144, "cpus": min(4, max(2, cores - 1))}
        mk = "--driver=docker --cpus=2 --memory=3584m --disk-size=30g"
    vm["disk"] = 80
    return vm, mk


def run_checks():
    """Returns a list of (level, title, detail). level: ok / warn / bad."""
    out = []
    osr = {}
    try:
        for line in open("/etc/os-release"):
            if "=" in line:
                k, v = line.rstrip().split("=", 1)
                osr[k] = v.strip('"')
    except Exception:
        pass
    like = (osr.get("ID", "") + " " + osr.get("ID_LIKE", "")).lower()
    name = osr.get("PRETTY_NAME", "Unknown Linux")
    if "ubuntu" in like:
        out.append(("ok", "Operating system", name))
    elif "debian" in like:
        out.append(("warn", "Operating system", f"{name}: Debian-based, should work but only Ubuntu is tested"))
    else:
        out.append(("bad", "Operating system", f"{name}: this installer needs Ubuntu (or a Ubuntu-based distro)"))

    flags = ""
    try:
        flags = open("/proc/cpuinfo").read()
    except Exception:
        pass
    if os.path.exists("/dev/kvm"):
        out.append(("ok", "Virtualization", "KVM is available"))
    elif re.search(r"\b(vmx|svm)\b", flags):
        out.append(("ok", "Virtualization", "Supported by the CPU (KVM is installed in the next step)"))
    else:
        out.append(("bad", "Virtualization", "Not available: enable Intel VT-x / AMD-V in your BIOS or UEFI settings"))

    ram = meminfo_gb()
    cores = os.cpu_count() or 1
    vm, _ = plan_resources(ram, cores)
    if ram >= 15.5:
        out.append(("ok", "Memory", f"{ram:.0f} GB · the VM gets {vm['memory'] // 1024} GB"))
    elif ram >= 11.5:
        out.append(("warn", "Memory", f"{ram:.0f} GB · the VM gets 8 GB; close other heavy apps while it runs"))
    elif ram >= 7.5:
        out.append(("warn", "Memory", f"{ram:.0f} GB · the VM gets 6 GB; everything will be slow and tight"))
    else:
        out.append(("bad", "Memory", f"{ram:.0f} GB · at least 8 GB is needed (16 GB recommended)"))
    out.append(("ok" if cores >= 4 else "warn", "Processor", f"{cores} cores" + ("" if cores >= 4 else " · 4 or more recommended")))

    try:
        st = os.statvfs(HOME)
        free = st.f_bavail * st.f_frsize / 1024 ** 3
        lvl = "ok" if free >= 60 else ("warn" if free >= 40 else "bad")
        out.append((lvl, "Disk space", f"{free:.0f} GB free in your home folder · 60 GB needed"))
    except Exception:
        out.append(("warn", "Disk space", "Could not check"))

    import concurrent.futures as cf
    ex = cf.ThreadPoolExecutor(max_workers=1)
    try:   # bounded even when DNS hangs (urllib's timeout doesn't cover name lookups)
        code, _ = ex.submit(dd.http, "https://github.com", "HEAD", timeout=8, opener=dd.INTERNET).result(timeout=10)
    except Exception:
        code = 0
    ex.shutdown(wait=False)
    out.append(("ok" if code and code < 500 else "bad", "Internet", "Connected" if code and code < 500 else "No connection to github.com"))
    if shutil.which("pkexec") or shutil.which("sudo"):
        out.append(("ok", "Administrator access", "You'll be asked for your password once, to install system packages"))
    else:
        out.append(("bad", "Administrator access", "Neither pkexec nor sudo is available"))
    return out


# ----------------------------------------------------------------------------- the root script (run once with pkexec)

ROOT_SCRIPT = r"""#!/bin/bash
set -euo pipefail
U="$1"
export DEBIAN_FRONTEND=noninteractive
echo "Updating package lists"
apt-get update -q
echo "Installing KVM, libvirt and build tools"
apt-get install -y -q curl ca-certificates gnupg git lsb-release qemu-kvm libvirt-daemon-system libvirt-clients \
  libvirt-dev ebtables dnsmasq-base libxslt1-dev libxml2-dev zlib1g-dev ruby-dev build-essential pkg-config
apt-get install -y -q libfuse2t64 >/dev/null 2>&1 || apt-get install -y -q libfuse2 >/dev/null 2>&1 || true
echo "Adding the HashiCorp repository for Vagrant"
CODENAME=$(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
install -d -m 0755 /usr/share/keyrings
curl -fsSL https://apt.releases.hashicorp.com/gpg | gpg --dearmor --yes -o /usr/share/keyrings/hashicorp-archive-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $CODENAME main" \
  > /etc/apt/sources.list.d/hashicorp.list
apt-get update -q
apt-get purge -y -q vagrant-libvirt >/dev/null 2>&1 || true   # Ubuntu's package conflicts with HashiCorp's Vagrant
apt-get install -y -q vagrant
echo "Giving $U access to virtual machines"
usermod -aG libvirt,kvm "$U"
systemctl enable --now libvirtd
virsh net-autostart default >/dev/null 2>&1 || true
virsh net-start default >/dev/null 2>&1 || true
echo "Host packages ready: $(vagrant --version)"
"""


# ----------------------------------------------------------------------------- runner

class StepError(Exception):
    pass


class Installer(QObject):
    line = Signal(str)
    step_state = Signal(str, str)        # step id, state (running / done / failed / skipped / warn)
    finished = Signal(bool)
    need_password = Signal()

    def __init__(self, state):
        super().__init__()
        self.state = state
        self._thread = None
        self._proc = None
        self._cancel = False
        self._pw_event = threading.Event()
        self._pw_value = None
        self.cfg = {}
        self.shell = None
        self.steps = [
            ("host", "Install system packages", "KVM, libvirt, Vagrant", 5, self.s_host),
            ("plugin", "Install the Vagrant libvirt plugin", "vagrant-libvirt", 3, self.s_plugin),
            ("repo", "Get the project from GitHub", "git clone + VM size for this computer", 1, self.s_repo),
            ("vm", "Create the Ubuntu VM", "vagrant up: downloads and provisions it", 22, self.s_vm),
            ("minikube", "Start Kubernetes", "Minikube + Jenkins access to the cluster", 4, self.s_minikube),
            ("sonar", "Start SonarQube", "Container + wait until it's ready", 3, self.s_sonar),
            ("sonarcfg", "Configure SonarQube", "Password, webhook, analysis token", 1, self.s_sonarcfg),
            ("jenkins", "Configure Jenkins", "Plugins, admin, credentials, pipeline job", 6, self.s_jenkins),
            ("monitoring", "Install Prometheus and Grafana", "kube-prometheus-stack with Helm", 6, self.s_monitoring),
            ("forwards", "Open the services to this computer", "Port-forwards for the app, Grafana, Prometheus", 1, self.s_forwards),
            ("token", "Connect the dashboard to Jenkins", "Jenkins API token", 1, self.s_token),
            ("build", "Run the first pipeline", "Build, test, analyse, push, deploy", 14, self.s_build),
            ("grafana", "Add the Grafana dashboard", "JVM (Micrometer), all backend pods", 1, self.s_grafana),
            ("apps", "Install the DevOps Dashboard", "App menu entries + settings", 1, self.s_apps),
        ]

    # ---------------------------------------------------------------- plumbing
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.busy():
            return
        self._cancel = False
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def cancel(self):
        self._cancel = True
        p = self._proc
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except Exception:
                p.terminate()

    def provide_password(self, pw):
        self._pw_value = pw
        self._pw_event.set()

    def log(self, text):
        self.line.emit(text)

    def check(self):
        if self._cancel:
            raise StepError("cancelled")

    def _setup_paths(self):
        inp = self.state["inputs"]
        base = os.path.expanduser(inp.get("base_dir") or f"{HOME}/devops-project")
        repo = os.path.join(base, "devops-app")
        self.cfg = {"infra_dir": os.path.join(repo, "infra"), "repo_dir": repo, "vm_ip": inp.get("vm_ip") or "192.168.56.10"}
        self.shell = dd.Shell(self.cfg)
        self.ip = self.cfg["vm_ip"]

    def _work(self):
        self._setup_paths()
        ok = True
        self.log(f"━━ {APP_NAME} {VERSION} · {datetime.datetime.now():%Y-%m-%d %H:%M}")
        for sid, title, _, _, fn in self.steps:
            if self._cancel:
                ok = False
                break
            if sid in self.state["done"] and sid not in ("forwards", "token", "apps"):
                self.step_state.emit(sid, "skipped")
                continue
            self.step_state.emit(sid, "running")
            self.log(f"\n▸ {title}")
            t0 = time.time()
            try:
                result = fn()
                self.state.mark(sid)
                self.step_state.emit(sid, "warn" if result == "warn" else "done")
                self.log(f"  ✓ {title} ({int(time.time() - t0)}s)")
            except StepError as e:
                self.step_state.emit(sid, "failed")
                self.log(f"  ✗ {title}: {e}")
                ok = False
                break
            except Exception as e:
                self.step_state.emit(sid, "failed")
                self.log(f"  ✗ {title}: unexpected error: {e!r}")
                ok = False
                break
        self.finished.emit(ok)

    def run(self, args, cwd=None, env=None, stdin_text=None, ok_codes=(0,), quiet=False):
        """Runs a command, streaming its output to the log. Returns (code, output)."""
        self.check()
        environ = dict(dd.HOST_ENV, GIT_TERMINAL_PROMPT="0", **(env or {}))
        try:
            self._proc = subprocess.Popen(args, cwd=cwd, env=environ, text=True, bufsize=1,
                                          stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        except FileNotFoundError as e:
            raise StepError(f"command not found: {e.filename}")
        if stdin_text is not None:
            try:
                self._proc.stdin.write(stdin_text)
                self._proc.stdin.close()
            except BrokenPipeError:
                pass
        out = []
        for raw in self._proc.stdout:
            t = dd.ANSI.sub("", raw).rstrip()
            if t:
                out.append(t)
                if not quiet:
                    self.log("  " + t)
        code = self._proc.wait()
        self._proc = None
        self.check()
        if code not in ok_codes:
            raise StepError(f"command failed (exit code {code})")
        return code, "\n".join(out)

    def vm(self, script, stdin_text=None, ok_codes=(0,), quiet=False):
        args, cwd = self.shell.vm_args(script)
        return self.run(args, cwd=cwd, stdin_text=stdin_text, ok_codes=ok_codes, quiet=quiet)

    def wait_for(self, what, fn, minutes, every=5):
        deadline = time.time() + minutes * 60
        last = 0
        while time.time() < deadline:
            self.check()
            if fn():
                return True
            if time.time() - last > 30:
                self.log(f"  waiting for {what}…")
                last = time.time()
            time.sleep(every)
        raise StepError(f"{what} not ready after {minutes} minutes")

    # ---------------------------------------------------------------- steps
    def s_host(self):
        user = os.environ.get("USER") or os.getlogin()
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write(ROOT_SCRIPT)
            path = f.name
        os.chmod(path, 0o755)
        try:
            if shutil.which("pkexec") and os.environ.get("DISPLAY", "") + os.environ.get("WAYLAND_DISPLAY", ""):
                self.log("  Ubuntu will ask for your password (once)")
                try:
                    self.run(["pkexec", "bash", path, user])
                    return
                except StepError as e:
                    if "126" in str(e) or "127" in str(e):
                        raise StepError("the password prompt was cancelled")
                    raise
            self._pw_event.clear()
            self.need_password.emit()
            self._pw_event.wait()
            if not self._pw_value:
                raise StepError("no password given")
            self.run(["sudo", "-S", "-p", "", "bash", path, user], stdin_text=self._pw_value + "\n")
            self._pw_value = None
        finally:
            os.unlink(path)

    def s_plugin(self):
        _, out = self.run(["vagrant", "plugin", "list"], quiet=True, ok_codes=(0, 1))
        if "vagrant-libvirt" in out:
            self.log("  already installed")
            return
        try:
            self.run(["vagrant", "plugin", "install", "vagrant-libvirt"])
        except StepError:
            self.log("  retrying with explicit libvirt paths")
            self.run(["vagrant", "plugin", "install", "vagrant-libvirt"],
                     env={"CONFIGURE_ARGS": "with-libvirt-include=/usr/include/libvirt with-libvirt-lib=/usr/lib/x86_64-linux-gnu"})

    def s_repo(self):
        inp = self.state["inputs"]
        url = inp.get("repo_url") or DEFAULT_REPO
        repo = self.cfg["repo_dir"]
        os.makedirs(os.path.dirname(repo), exist_ok=True)
        if os.path.isdir(os.path.join(repo, ".git")):
            self.log(f"  {repo} already exists: updating it")
            self.run(["git", "-C", repo, "pull", "--ff-only"], ok_codes=(0, 1))
        else:
            self.run(["git", "clone", url if url.endswith(".git") else url + ".git", repo])
        if inp.get("git_name"):
            self.run(["git", "-C", repo, "config", "user.name", inp["git_name"]], quiet=True)
        if inp.get("git_email"):
            self.run(["git", "-C", repo, "config", "user.email", inp["git_email"]], quiet=True)
        vagrantfile = Path(self.cfg["infra_dir"]) / "Vagrantfile"
        if not vagrantfile.exists():
            raise StepError(f"{vagrantfile} not found: the repository needs its infra/ folder")
        vm, mk = plan_resources(meminfo_gb(), os.cpu_count() or 1)
        vm["ip"] = self.ip
        (Path(self.cfg["infra_dir"]) / "local.yml").write_text(
            "# Written by DevOps Setup for this computer (not committed)\n" + "".join(f"{k}: {v}\n" for k, v in vm.items()))
        text = vagrantfile.read_text()
        if "local.yml" not in text:
            self.log("  this Vagrantfile has fixed sizes: adapting the local copy to this computer")
            text = re.sub(r"(lv\.memory\s*=\s*)\d+", rf"\g<1>{vm['memory']}", text)
            text = re.sub(r"(lv\.cpus\s*=\s*)\d+", rf"\g<1>{vm['cpus']}", text)
            vagrantfile.write_text(text)
        self.state["results"]["minikube_args"] = mk
        self.state.save()
        self.log(f"  VM: {vm['memory'] // 1024} GB RAM, {vm['cpus']} CPUs · Minikube: {mk}")

    def s_vm(self):
        self.log("  The first start downloads the Ubuntu box (~1 GB) and installs Docker, Jenkins and Kubernetes tools")
        self.log("  inside it. This is the longest step: 15–25 minutes.")
        self.run(dd.vagrant_argv(["vagrant", "up", "--provider=libvirt"]), cwd=self.cfg["infra_dir"])
        self.shell.reset()
        self.wait_for("SSH", lambda: dd.tcp_open(self.ip, 22, 2) and self.shell.ssh_base() is not None, 5, 4)
        self.vm("echo \"Connected to $(hostname): $(nproc) CPUs, $(free -h | awk '/Mem/ {print $2}') RAM\"")

    def s_minikube(self):
        mk = self.state["results"].get("minikube_args", "--driver=docker --cpus=4 --memory=6g --disk-size=40g")
        self.vm(
            "if minikube status --format '{{.Host}} {{.APIServer}}' 2>/dev/null | grep -q 'Running Running'; "
            f"then echo 'Minikube already running'; else minikube start {mk}; fi\n"
            "minikube addons enable metrics-server\n"
            "kubectl config view --flatten --minify > /tmp/kc\n"
            "sudo mkdir -p /var/lib/jenkins/.kube && sudo cp /tmp/kc /var/lib/jenkins/.kube/config && rm /tmp/kc\n"
            "sudo chown -R jenkins:jenkins /var/lib/jenkins/.kube && sudo chmod 600 /var/lib/jenkins/.kube/config\n"
            "sudo -u jenkins kubectl get nodes")

    def s_sonar(self):
        self.vm(
            "if docker ps -a --format '{{.Names}}' | grep -qx sonarqube; then docker start sonarqube; else "
            "docker run -d --name sonarqube --restart unless-stopped -p 9000:9000 "
            "-v sonarqube_data:/opt/sonarqube/data -v sonarqube_extensions:/opt/sonarqube/extensions "
            "-v sonarqube_logs:/opt/sonarqube/logs sonarqube:community; fi")
        self.wait_for("SonarQube", lambda: '"UP"' in dd.http(f"http://{self.ip}:9000/api/system/status", timeout=4)[1], 8)

    def _form(self, path, fields, auth):
        data = urllib.parse.urlencode(fields).encode()
        return dd.http(f"http://{self.ip}:9000{path}", "POST", data,
                       {"Content-Type": "application/x-www-form-urlencoded"}, timeout=15, auth=auth)

    def s_sonarcfg(self):
        pw = self.state.secret("sonar_admin")
        base = f"http://{self.ip}:9000"
        valid = lambda user, p: '"valid":true' in dd.http(base + "/api/authentication/validate", auth=(user, p), timeout=8)[1].replace(" ", "")
        if valid("admin", pw):
            self.log("  admin password already set")
        else:
            code, body = self._form("/api/users/change_password",
                                    {"login": "admin", "previousPassword": "admin", "password": pw}, ("admin", "admin"))
            if code not in (200, 204):
                raise StepError(f"could not set the admin password (HTTP {code}). If you changed it by hand, "
                                "reset SonarQube (guide, step 5) and run this installer again")
            self.log("  admin password set")
        auth = ("admin", pw)
        for fields in ({"key": "sonar.validateWebhooks.allowedAddresses", "values": self.ip},
                       {"key": "sonar.validateWebhooks.allowedAddresses", "value": self.ip},
                       {"key": "sonar.validateWebhooks", "value": "false"}):
            code, _ = self._form("/api/settings/set", fields, auth)
            if code in (200, 204):
                self.log(f"  webhook address allowed ({fields['key']})")
                break
        hook = f"http://{self.ip}:8080/sonarqube-webhook/"
        code, body = dd.http(base + "/api/webhooks/list", auth=auth, timeout=10)
        if hook in body:
            self.log("  webhook already exists")
        else:
            code, body = self._form("/api/webhooks/create", {"name": "jenkins", "url": hook}, auth)
            if code not in (200, 201):
                raise StepError(f"could not create the webhook (HTTP {code}): {body[:200]}")
            self.log("  webhook → Jenkins created")
        name = f"jenkins-{datetime.datetime.now():%Y%m%d-%H%M%S}"
        code, body = self._form("/api/user_tokens/generate", {"name": name, "type": "GLOBAL_ANALYSIS_TOKEN"}, auth)
        if code != 200:
            code, body = self._form("/api/user_tokens/generate", {"name": name}, auth)
        if code != 200:
            raise StepError(f"could not create an analysis token (HTTP {code}): {body[:200]}")
        self.state["results"]["sonar_token"] = json.loads(body)["token"]
        self.state.save()
        self.log("  analysis token created")

    def casc_yaml(self):
        q = json.dumps   # JSON strings are valid YAML double-quoted strings
        inp, res = self.state["inputs"], self.state["results"]
        repo = inp.get("repo_url") or DEFAULT_REPO
        repo = repo if repo.endswith(".git") else repo + ".git"
        job = (f"pipelineJob('{JOB}') {{\n  definition {{\n    cpsScm {{\n      scm {{\n        git {{\n"
               f"          remote {{ url({q(repo)}) }}\n          branch('*/main')\n        }}\n      }}\n"
               f"      scriptPath('Jenkinsfile')\n      lightweight(true)\n    }}\n  }}\n}}\n")
        job_block = "".join("        " + ln + "\n" for ln in job.splitlines())
        return f"""# Written by DevOps Setup
jenkins:
  systemMessage: "Configured by DevOps Setup"
  numExecutors: 2
  securityRealm:
    local:
      allowsSignup: false
      users:
        - id: "admin"
          password: {q(self.state.secret('jenkins_admin'))}
  authorizationStrategy:
    loggedInUsersCanDoAnything:
      allowAnonymousRead: false
  globalNodeProperties:
    - envVars:
        env:
          - key: "DOCKERHUB_USER"
            value: {q(inp['dockerhub_user'])}
unclassified:
  location:
    url: "http://{self.ip}:8080/"
  sonarGlobalConfiguration:
    buildWrapperEnabled: true
    installations:
      - name: "sonarqube"
        serverUrl: "http://localhost:9000"
        credentialsId: "sonar-token"
credentials:
  system:
    domainCredentials:
      - credentials:
          - usernamePassword:
              scope: GLOBAL
              id: "dockerhub-creds"
              description: "Docker Hub push token"
              username: {q(inp['dockerhub_user'])}
              password: {q(inp['dockerhub_token'])}
          - string:
              scope: GLOBAL
              id: "sonar-token"
              description: "SonarQube analysis token"
              secret: {q(res['sonar_token'])}
jobs:
  - script: |
{job_block}"""

    def s_jenkins(self):
        self.log("  installing plugins with the Jenkins plugin manager")
        self.vm(
            "set -e\n"
            "V=$(curl -fsSI https://github.com/jenkinsci/plugin-installation-manager-tool/releases/latest "
            "| awk -F/ 'tolower($1) ~ /^location:/ {print $NF}' | tr -d '\\r')\n"
            "curl -fsSL -o /tmp/jpm.jar \"https://github.com/jenkinsci/plugin-installation-manager-tool/releases/download/$V/jenkins-plugin-manager-$V.jar\"\n"
            "WAR=/usr/share/java/jenkins.war; [ -f $WAR ] || WAR=$(dpkg -L jenkins | grep 'jenkins.war$' | head -n1)\n"
            "sudo mkdir -p /var/lib/jenkins/plugins\n"
            f"sudo java -jar /tmp/jpm.jar --war \"$WAR\" --plugin-download-directory /var/lib/jenkins/plugins --plugins {PLUGINS} "
            "| grep -vE '^(Downloaded|Will use|Skipping|Plugin download location)' | tail -n 15\n"
            "sudo chown -R jenkins:jenkins /var/lib/jenkins/plugins\n"
            "echo \"$(ls /var/lib/jenkins/plugins/*.jpi 2>/dev/null | wc -l) plugins in place\"")
        self.log("  writing the Jenkins configuration (configuration as code)")
        self.vm("sudo tee /var/lib/jenkins/casc.yaml >/dev/null && sudo chown jenkins:jenkins /var/lib/jenkins/casc.yaml "
                "&& sudo chmod 600 /var/lib/jenkins/casc.yaml && echo 'casc.yaml written'", stdin_text=self.casc_yaml())
        self.vm(
            "sudo mkdir -p /etc/systemd/system/jenkins.service.d\n"
            "printf '[Service]\\nEnvironment=\"JAVA_OPTS=-Djava.awt.headless=true -Djenkins.install.runSetupWizard=false\"\\n"
            "Environment=\"CASC_JENKINS_CONFIG=/var/lib/jenkins/casc.yaml\"\\n' | sudo tee /etc/systemd/system/jenkins.service.d/devops-setup.conf >/dev/null\n"
            "sudo systemctl daemon-reload\n"
            "sudo systemctl restart jenkins || true\n"
            "echo 'Jenkins restarting with the new configuration'")
        pw = self.state.secret("jenkins_admin")

        def ready():
            code, body = dd.http(f"http://{self.ip}:8080/whoAmI/api/json", auth=("admin", pw), timeout=5)
            return code == 200 and '"authenticated":true' in body.replace(" ", "")
        try:
            self.wait_for("Jenkins", ready, 8)
        except StepError:
            self.log("  Jenkins did not come up. Its last log lines:")
            self.vm("sudo journalctl -u jenkins -n 40 --no-pager | cut -c1-220", ok_codes=(0, 1))
            raise
        code, _ = dd.http(f"http://{self.ip}:8080/job/{JOB}/api/json", auth=("admin", pw), timeout=8)
        if code != 200:
            raise StepError(f"Jenkins is up but the {JOB} job is missing (HTTP {code})")
        self.log(f"  Jenkins ready · admin user, credentials, SonarQube server and the {JOB} job are configured")

    def s_monitoring(self):
        gpw = self.state.secret("grafana_admin")
        self.vm(
            "helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true\n"
            "helm repo update >/dev/null\n"
            "if helm status monitoring -n monitoring >/dev/null 2>&1; then echo 'Already installed'; else\n"
            "helm install monitoring prometheus-community/kube-prometheus-stack --namespace monitoring --create-namespace "
            "--set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false --set alertmanager.enabled=false "
            f"--set grafana.adminPassword={shlex.quote(gpw)} --wait --timeout 15m; fi\n"
            "kubectl -n monitoring rollout status deploy/monitoring-grafana --timeout=600s\n"
            f"kubectl -n monitoring exec deploy/monitoring-grafana -c grafana -- grafana cli admin reset-admin-password {shlex.quote(gpw)} "
            ">/dev/null 2>&1 && echo 'Grafana admin password set'")

    def s_forwards(self):
        self.vm(dd.FORWARDS_START)

    def s_token(self):
        pw = self.state.secret("jenkins_admin")
        jar = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
        auth = ("admin", pw)
        code, body = dd.http(f"http://{self.ip}:8080/crumbIssuer/api/json", auth=auth, timeout=10, opener=op)
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if code == 200:
            c = json.loads(body)
            headers[c["crumbRequestField"]] = c["crumb"]
        data = urllib.parse.urlencode({"newTokenName": f"dashboard-{datetime.datetime.now():%Y%m%d-%H%M%S}"}).encode()
        code, body = dd.http(f"http://{self.ip}:8080/me/descriptorByName/jenkins.security.ApiTokenProperty/generateNewToken",
                             "POST", data, headers, timeout=15, auth=auth, opener=op)
        if code != 200:
            raise StepError(f"could not create a Jenkins API token (HTTP {code})")
        self.state["results"]["jenkins_api_token"] = json.loads(body)["data"]["tokenValue"]
        self.state.save()
        self.log("  API token created for the dashboard")

    def s_build(self):
        auth = ("admin", self.state["results"]["jenkins_api_token"])
        base = f"http://{self.ip}:8080/job/{JOB}"
        code, body = dd.http(base + "/lastBuild/api/json?tree=number,result", auth=auth, timeout=8)
        if code == 200 and '"SUCCESS"' in body:
            self.log("  a successful build already exists")
            return
        before = json.loads(body).get("number", 0) if code == 200 else 0
        code, _ = dd.http(base + "/build", "POST", b"", auth=auth, timeout=15)
        if code not in (200, 201):
            raise StepError(f"could not start the build (HTTP {code})")
        self.log("  build queued: Maven, tests, SonarQube, Quality Gate, Docker images, push, deploy (10–15 min)")
        info = {}

        def started():
            c, b = dd.http(base + "/lastBuild/api/json?tree=number,result,building", auth=auth, timeout=8)
            if c == 200:
                info.update(json.loads(b))
            return info.get("number", 0) > before
        self.wait_for("the build to start", started, 5)
        num = info["number"]
        self.log(f"  build #{num} running · http://{self.ip}:8080/job/{JOB}/{num}/")
        last_stage = [""]

        def done():
            c, b = dd.http(f"{base}/{num}/api/json?tree=result,building", auth=auth, timeout=8)
            c2, b2 = dd.http(f"{base}/{num}/wfapi/describe", auth=auth, timeout=8)
            if c2 == 200:
                try:
                    stages = [s for s in json.loads(b2).get("stages", []) if s.get("status") in ("IN_PROGRESS", "SUCCESS", "FAILED")]
                    if stages and stages[-1]["name"] != last_stage[0]:
                        last_stage[0] = stages[-1]["name"]
                        self.log(f"  stage: {last_stage[0]}")
                except Exception:
                    pass
            if c == 200:
                info.update(json.loads(b))
                return not info.get("building", True) and info.get("result")
            return False
        self.wait_for(f"build #{num}", done, 45, 10)
        if info.get("result") != "SUCCESS":
            self.log(f"  build #{num} finished with {info.get('result')}. Last lines of its log:")
            _, text = dd.http(f"{base}/{num}/consoleText", auth=auth, timeout=15)
            for ln in text.strip().splitlines()[-25:]:
                self.log("    " + ln)
            raise StepError(f"the first pipeline run ended with {info.get('result')}")
        self.log(f"  build #{num} SUCCESS: the app is deployed")
        self.log("  reconnecting the port-forwards to the new pods")
        self.vm(dd.FORWARDS_START, ok_codes=(0, 1))

    def s_grafana(self):
        gpw = self.state.secret("grafana_admin")
        code, body = dd.http("https://grafana.com/api/dashboards/4701/revisions/latest/download", timeout=30, opener=dd.INTERNET)
        if code != 200:
            self.log(f"  could not download dashboard 4701 from grafana.com (HTTP {code}): import it by hand later")
            return "warn"
        text = body.replace("${DS_PROMETHEUS}", "prometheus")
        dash = json.loads(text)
        dash.pop("__inputs", None)
        dash.pop("__requires", None)
        dash["id"] = None
        dash["uid"] = "jvm-micrometer"
        for var in dash.get("templating", {}).get("list", []):
            if var.get("name") == "instance":
                var["includeAll"] = True
                var["multi"] = True
                var["current"] = {"selected": True, "text": ["All"], "value": ["$__all"]}
            if var.get("type") == "datasource":
                var["current"] = {"selected": True, "text": "Prometheus", "value": "prometheus"}
        dash["time"] = {"from": "now-15m", "to": "now"}
        payload = json.dumps({"dashboard": dash, "overwrite": True, "folderId": 0}).encode()
        code, body = dd.http(f"http://{self.ip}:3000/api/dashboards/db", "POST", payload, {"Content-Type": "application/json"},
                             timeout=20, auth=("admin", gpw))
        if code != 200:
            self.log(f"  Grafana answered HTTP {code}: {body[:200]}")
            return "warn"
        self.log(f"  dashboard ready: http://{self.ip}:3000/d/jvm-micrometer")

    def s_apps(self):
        res, inp = self.state["results"], self.state["inputs"]
        cfg = dd.Config()
        cfg.update({
            "infra_dir": self.cfg["infra_dir"], "repo_dir": self.cfg["repo_dir"], "vm_ip": self.ip,
            "minikube_args": res.get("minikube_args", cfg["minikube_args"]), "jenkins_job": JOB,
            "jenkins_user": "admin", "jenkins_token": res.get("jenkins_api_token", ""),
            "dockerhub_user": inp["dockerhub_user"], "github_url": (inp.get("repo_url") or DEFAULT_REPO).removesuffix(".git"),
        })
        cfg.save()
        self.log(f"  dashboard settings written to {dd.Config.path}")
        creds = {
            "jenkins": {"url": f"http://{self.ip}:8080", "user": "admin", "password": self.state.secret("jenkins_admin"),
                        "api_token": res.get("jenkins_api_token", "")},
            "sonarqube": {"url": f"http://{self.ip}:9000", "user": "admin", "password": self.state.secret("sonar_admin"),
                          "analysis_token": res.get("sonar_token", "")},
            "grafana": {"url": f"http://{self.ip}:3000", "user": "admin", "password": self.state.secret("grafana_admin")},
            "dockerhub": {"user": inp["dockerhub_user"]},
            "application": f"http://{self.ip}:8081",
            "prometheus": f"http://{self.ip}:9090",
        }
        CRED_PATH.write_text(json.dumps(creds, indent=2))
        os.chmod(CRED_PATH, 0o600)
        self.log(f"  passwords and tokens saved to {CRED_PATH} (readable only by you)")
        src = os.environ.get("APPIMAGE")
        if not src or not os.path.isfile(src):
            self.log("  running from source: skipping the app menu entries")
            return
        apps = Path(HOME) / "Applications"
        apps.mkdir(exist_ok=True)
        dest = apps / "DevOps-Suite.AppImage"
        if os.path.realpath(src) != os.path.realpath(dest):
            shutil.copy2(src, dest)
        os.chmod(dest, 0o755)
        icon_dir = Path(HOME) / ".local/share/icons/hicolor/256x256/apps"
        icon_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(__file__).resolve().parent / "devops-dashboard.png", icon_dir / "devops-dashboard.png")
        desk = Path(HOME) / ".local/share/applications"
        desk.mkdir(parents=True, exist_ok=True)
        for fname, name, arg, comment in (("devops-dashboard.desktop", "DevOps Dashboard", "--dashboard", "Control panel for the DevOps project"),
                                          ("devops-setup.desktop", "DevOps Setup", "", "Install or repair the DevOps project")):
            (desk / fname).write_text(
                f"[Desktop Entry]\nType=Application\nName={name}\nComment={comment}\n"
                f"Exec=\"{dest}\" {arg}\nIcon=devops-dashboard\nCategories=Development;\nTerminal=false\n"
                f"StartupWMClass={'devops-dashboard' if arg else 'devops-setup'}\n")
        subprocess.run(["update-desktop-database", str(desk)], capture_output=True, env=dd.HOST_ENV)
        self.log(f"  installed {dest} and added DevOps Dashboard + DevOps Setup to the app menu")


# ----------------------------------------------------------------------------- UI

def row_label(text, name):
    lb = QLabel(text)
    lb.setObjectName(name)
    lb.setWordWrap(True)
    return lb


class StepRow(QFrame):
    ICONS = {"pending": "○", "running": "●", "done": "✓", "skipped": "✓", "failed": "✕", "warn": "!"}

    def __init__(self, title, sub, minutes):
        super().__init__()
        self.setObjectName("stepRow")
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 8, 14, 8)
        h.setSpacing(12)
        self.icon = QLabel("○")
        self.icon.setObjectName("stepIcon")
        self.icon.setFixedWidth(18)
        self.icon.setAlignment(Qt.AlignCenter)
        h.addWidget(self.icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.title = row_label(title, "stepTitle")
        col.addWidget(self.title)
        col.addWidget(row_label(sub, "faint"))
        h.addLayout(col, 1)
        self.time = row_label(f"~{minutes} min", "faint")
        h.addWidget(self.time)
        self.minutes = minutes
        self.t0 = None
        self.set("pending")

    def set(self, state):
        self.state = state
        self.icon.setText(self.ICONS[state])
        self.setProperty("state", state)
        self.icon.setProperty("state", state)
        dd.repolish(self)
        dd.repolish(self.icon)
        if state == "running":
            self.t0 = time.time()
        elif state in ("done", "failed", "warn") and self.t0:
            s = int(time.time() - self.t0)
            self.time.setText(f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s")
        elif state == "skipped":
            self.time.setText("done earlier")


class SetupWindow(QMainWindow):
    def __init__(self, preview=None):
        super().__init__()
        dd.init_ui_calls()
        self.preview = preview
        self.state = State()
        self.inst = Installer(self.state)
        self.setWindowTitle(APP_NAME)
        self.resize(1120, 780)
        self.setMinimumSize(960, 680)
        icon = Path(__file__).resolve().parent / "devops-dashboard.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))

        root = QWidget()
        root.setObjectName("root")
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self._sidebar())
        content = QWidget()
        content.setObjectName("content")
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._check_page())
        self.stack.addWidget(self._accounts_page())
        self.stack.addWidget(self._install_page())
        self.stack.addWidget(self._finish_page())
        v.addWidget(self.stack)
        h.addWidget(content, 1)
        self.setCentralWidget(root)

        self.inst.line.connect(self._log)
        self.inst.step_state.connect(self._step_state)
        self.inst.finished.connect(self._finished)
        self.inst.need_password.connect(self._ask_password)
        self.go(0)
        if preview is None:
            QTimer.singleShot(150, self.recheck)
        else:
            self._fill_preview(preview)

    # ---------------------------------------------------------------- layout
    def _sidebar(self):
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(240)
        v = QVBoxLayout(side)
        v.setContentsMargins(24, 24, 24, 20)
        v.setSpacing(0)
        brand = QHBoxLayout()
        logo = QLabel()
        icon = Path(__file__).resolve().parent / "devops-dashboard.png"
        if icon.exists():
            logo.setPixmap(QIcon(str(icon)).pixmap(28, 28))
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(dd.label("DevOps", "brand"))
        names.addWidget(dd.label("Setup", "brandSub"))
        brand.addLayout(names)
        brand.addStretch(1)
        v.addLayout(brand)
        v.addSpacing(34)
        self.side_steps = []
        for i, (title, sub) in enumerate((("Check your computer", "Hardware and system"),
                                          ("Accounts", "Docker Hub and GitHub"),
                                          ("Install", "Fully automatic"),
                                          ("Finish", "Logins and next steps"))):
            row = QHBoxLayout()
            row.setSpacing(12)
            num = QLabel(str(i + 1))
            num.setObjectName("stepNum")
            num.setFixedSize(26, 26)
            num.setAlignment(Qt.AlignCenter)
            row.addWidget(num, 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(1)
            t = dd.label(title, "sideTitle")
            col.addWidget(t)
            col.addWidget(dd.label(sub, "faint"))
            row.addLayout(col, 1)
            v.addLayout(row)
            v.addSpacing(18)
            self.side_steps.append((num, t))
        v.addStretch(1)
        v.addWidget(dd.label(f"v{VERSION} · for Ubuntu", "faint"))
        return side

    def _page(self, title, subtitle):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(36, 30, 36, 24)
        v.setSpacing(16)
        v.addWidget(dd.page_header(title, subtitle))
        return page, v

    def _nav(self, v, back=None, next_text=None, next_slot=None, kind="primary"):
        h = QHBoxLayout()
        h.addStretch(1)
        if back is not None:
            h.addWidget(dd.button("Back", lambda: self.go(back)))
        nb = None
        if next_text:
            nb = dd.button(next_text, next_slot, kind)
            h.addWidget(nb)
        v.addLayout(h)
        return nb

    def _check_page(self):
        page, v = self._page("Set up the DevOps project",
                             "This installs everything needed to run the project on this computer: an Ubuntu VM with Jenkins, "
                             "SonarQube, Kubernetes, Prometheus and Grafana, plus the DevOps Dashboard. After the next page it runs "
                             "on its own, in about 45–60 minutes.")
        card = QFrame()
        card.setObjectName("card")
        self.check_grid = QGridLayout(card)
        self.check_grid.setContentsMargins(22, 18, 22, 18)
        self.check_grid.setHorizontalSpacing(14)
        self.check_grid.setVerticalSpacing(12)
        v.addWidget(card)
        self.check_note = dd.label("Checking…", "muted", wrap=True)
        v.addWidget(self.check_note)
        v.addStretch(1)
        h = QHBoxLayout()
        h.addWidget(dd.button("Check again", self.recheck))
        h.addStretch(1)
        self.check_next = dd.button("Continue", lambda: self.go(1), "primary")
        self.check_next.setEnabled(False)
        h.addWidget(self.check_next)
        v.addLayout(h)
        return page

    def _accounts_page(self):
        page, v = self._page("Accounts",
                             "This is the only information the installer needs. Everything else (passwords for Jenkins, "
                             "SonarQube and Grafana, tokens, credentials) is generated and configured automatically.")
        inp = self.state["inputs"]
        git_name = subprocess.run(["git", "config", "--global", "user.name"], capture_output=True, text=True, env=dd.HOST_ENV).stdout.strip() if shutil.which("git") else ""
        git_mail = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True, env=dd.HOST_ENV).stdout.strip() if shutil.which("git") else ""

        def card(title, text):
            c = QFrame()
            c.setObjectName("card")
            cv = QVBoxLayout(c)
            cv.setContentsMargins(22, 18, 22, 18)
            cv.setSpacing(10)
            cv.addWidget(dd.label(title, "cardTitle"))
            cv.addWidget(dd.label(text, "muted", wrap=True))
            return c, cv

        def field(cv, label, value="", secret=False, placeholder=""):
            row = QHBoxLayout()
            lb = dd.label(label, "fieldLabel")
            lb.setFixedWidth(150)
            row.addWidget(lb)
            e = QLineEdit(value)
            e.setPlaceholderText(placeholder)
            if secret:
                e.setEchoMode(QLineEdit.Password)
            row.addWidget(e, 1)
            cv.addLayout(row)
            return e

        c, cv = card("Docker Hub", "Jenkins pushes your images here. Create a free account if you don't have one, then an "
                                   "access token with Read & Write permission.")
        self.dh_user = field(cv, "Username", inp.get("dockerhub_user", ""), placeholder="your Docker Hub username (lowercase)")
        self.dh_token = field(cv, "Access token", inp.get("dockerhub_token", ""), True, "dckr_pat_…")
        row = QHBoxLayout()
        row.addSpacing(156)
        row.addWidget(dd.button("Create account", lambda: self.open("https://app.docker.com/signup")))
        row.addWidget(dd.button("Create access token", lambda: self.open("https://app.docker.com/settings/personal-access-tokens/create")))
        row.addStretch(1)
        cv.addLayout(row)
        v.addWidget(c)

        c, cv = card("GitHub repository", "The project Jenkins builds. Keep the group repository, or use your own fork if you "
                                          "want to push changes (the Dashboard's \"Push demo change\" needs write access).")
        self.repo = field(cv, "Repository URL", inp.get("repo_url", DEFAULT_REPO))
        self.git_name = field(cv, "Your name", inp.get("git_name", git_name), placeholder="for git commits (optional)")
        self.git_email = field(cv, "Your email", inp.get("git_email", git_mail), placeholder="for git commits (optional)")
        v.addWidget(c)

        c, cv = card("Advanced", "Leave these as they are unless something on your network already uses this address.")
        self.vm_ip = field(cv, "VM IP address", inp.get("vm_ip", "192.168.56.10"))
        self.base_dir = field(cv, "Install folder", inp.get("base_dir", f"{HOME}/devops-project"))
        v.addWidget(c)
        v.addStretch(1)
        outer = QWidget()
        ov = QVBoxLayout(outer)
        ov.setContentsMargins(0, 0, 0, 0)
        ov.setSpacing(0)
        ov.addWidget(dd.scroll(page), 1)
        bar = QWidget()
        bv = QVBoxLayout(bar)
        bv.setContentsMargins(36, 10, 36, 24)
        self.acc_msg = dd.label("", "muted", wrap=True)
        bv.addWidget(self.acc_msg)
        self.acc_next = self._nav(bv, 0, "Verify and continue", self.verify_accounts)
        ov.addWidget(bar)
        return outer

    def _install_page(self):
        page, v = self._page("Install", "Runs on its own. You can leave the computer; if something fails, fix it and "
                                        "press Retry: finished steps are skipped.")
        top = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        top.addWidget(self.progress, 1)
        self.eta = dd.label("Ready to start", "muted")
        self.eta.setMinimumWidth(220)
        self.eta.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(self.eta)
        v.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        steps = QFrame()
        steps.setObjectName("card")
        sv = QVBoxLayout(steps)
        sv.setContentsMargins(6, 8, 6, 8)
        sv.setSpacing(0)
        self.rows = {}
        for sid, title, sub, mins, _ in self.inst.steps:
            r = StepRow(title, sub, mins)
            self.rows[sid] = r
            sv.addWidget(r)
        sv.addStretch(1)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setWidget(steps)
        sa.setMinimumWidth(400)
        split.addWidget(sa)
        logbox = QFrame()
        logbox.setObjectName("card")
        lv = QVBoxLayout(logbox)
        lv.setContentsMargins(0, 10, 0, 0)
        lh = QHBoxLayout()
        lh.setContentsMargins(18, 0, 12, 0)
        lh.addWidget(dd.label("Details", "logTitle"))
        lh.addStretch(1)
        lh.addWidget(dd.button("Copy", lambda: QApplication.clipboard().setText(self.logview.toPlainText()), "flat"))
        lv.addLayout(lh)
        self.logview = QPlainTextEdit()
        self.logview.setObjectName("log")
        self.logview.setReadOnly(True)
        self.logview.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.logview.setMaximumBlockCount(20000)
        lv.addWidget(self.logview, 1)
        split.addWidget(logbox)
        split.setSizes([430, 560])
        split.setHandleWidth(14)
        v.addWidget(split, 1)
        h = QHBoxLayout()
        self.cancel_btn = dd.button("Cancel", self.cancel_install)
        self.cancel_btn.setEnabled(False)
        h.addWidget(self.cancel_btn)
        h.addStretch(1)
        self.start_btn = dd.button("Start installation", self.start_install, "primary")
        h.addWidget(self.start_btn)
        v.addLayout(h)
        return page

    def _finish_page(self):
        page, v = self._page("All set", "Everything is installed and configured. Your logins are below and saved in a private file.")
        self.finish_card = QFrame()
        self.finish_card.setObjectName("card")
        self.finish_grid = QGridLayout(self.finish_card)
        self.finish_grid.setContentsMargins(22, 16, 22, 16)
        self.finish_grid.setHorizontalSpacing(18)
        self.finish_grid.setVerticalSpacing(10)
        v.addWidget(self.finish_card)
        self.finish_note = dd.label("", "muted", wrap=True)
        v.addWidget(self.finish_note)
        v.addStretch(1)
        h = QHBoxLayout()
        h.addWidget(dd.button("Open credentials file", lambda: self.open(QUrl.fromLocalFile(str(CRED_PATH)).toString())))
        h.addStretch(1)
        h.addWidget(dd.button("Close", self.close))
        h.addWidget(dd.button("Open DevOps Dashboard", self.launch_dashboard, "primary"))
        v.addLayout(h)
        return dd.scroll(page)

    # ---------------------------------------------------------------- navigation
    def go(self, i):
        self.stack.setCurrentIndex(i)
        for j, (num, title) in enumerate(self.side_steps):
            st = "done" if j < i else ("current" if j == i else "todo")
            num.setProperty("state", st)
            title.setProperty("state", st)
            num.setText("✓" if st == "done" else str(j + 1))
            dd.repolish(num)
            dd.repolish(title)

    def open(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def _log(self, text):
        self.logview.appendPlainText(text)
        self.logview.moveCursor(QTextCursor.End)

    # ---------------------------------------------------------------- page 1
    def recheck(self):
        self.check_note.setText("Checking…")
        self.check_next.setEnabled(False)

        def work():
            res = run_checks()
            dd.on_ui(lambda: self._show_checks(res))
        threading.Thread(target=work, daemon=True).start()

    def _show_checks(self, res):
        while self.check_grid.count():
            w = self.check_grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        for r, (lvl, title, detail) in enumerate(res):
            dot = dd.Dot(10)
            dot.set_level(lvl)
            self.check_grid.addWidget(dot, r, 0, Qt.AlignVCenter)
            self.check_grid.addWidget(dd.label(title, "cardTitle"), r, 1)
            self.check_grid.addWidget(dd.label(detail, "detail", wrap=True), r, 2)
        self.check_grid.setColumnStretch(2, 1)
        bad = [t for lvl, t, _ in res if lvl == "bad"]
        warn = [t for lvl, t, _ in res if lvl == "warn"]
        if bad:
            self.check_note.setText("Fix the red items above, then press Check again.")
        elif warn:
            self.check_note.setText("You can continue: the yellow items are warnings, not blockers.")
        else:
            self.check_note.setText("This computer is ready.")
        if self.state["done"]:
            self.check_note.setText(self.check_note.text() + f"  A previous installation stopped after {len(self.state['done'])} steps: it will continue from there.")
        self.check_next.setEnabled(not bad)

    # ---------------------------------------------------------------- page 2
    def verify_accounts(self):
        user = self.dh_user.text().strip().lower()
        token = self.dh_token.text().strip()
        repo = self.repo.text().strip().removesuffix("/")
        ip = self.vm_ip.text().strip()
        if not user or not token:
            self.acc_msg.setText("Enter your Docker Hub username and access token.")
            return
        if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip):
            self.acc_msg.setText("The VM IP address doesn't look valid.")
            return
        self.acc_msg.setText("Checking your Docker Hub token and the repository…")
        self.acc_next.setEnabled(False)

        def work():
            msgs = []
            body = json.dumps({"username": user, "password": token}).encode()
            code, _ = dd.http("https://hub.docker.com/v2/users/login", "POST", body, {"Content-Type": "application/json"},
                              timeout=20, opener=dd.INTERNET)
            if code != 200:
                msgs.append("Docker Hub rejected this username and token." if code in (401, 403) else
                            f"Could not reach Docker Hub (HTTP {code or 'no answer'}).")
            rcode, _ = dd.http(repo, timeout=15, opener=dd.INTERNET)
            if rcode != 200:
                msgs.append(f"The repository {repo} is not reachable (HTTP {rcode or 'no answer'}). It must be public.")
            dd.on_ui(lambda: self._accounts_checked(msgs, user, token, repo, ip))
        threading.Thread(target=work, daemon=True).start()

    def _accounts_checked(self, msgs, user, token, repo, ip):
        self.acc_next.setEnabled(True)
        if msgs:
            self.acc_msg.setText("  ".join(msgs))
            return
        self.state["inputs"].update({
            "dockerhub_user": user, "dockerhub_token": token, "repo_url": repo, "vm_ip": ip,
            "git_name": self.git_name.text().strip(), "git_email": self.git_email.text().strip(),
            "base_dir": self.base_dir.text().strip(),
        })
        self.state.save()
        self.acc_msg.setText("✓ Docker Hub token and repository verified.")
        if self.state["done"]:
            self.start_btn.setText("Continue installation")
            for sid in self.state["done"]:
                if sid in self.rows:
                    self.rows[sid].set("skipped")
        self.go(2)

    # ---------------------------------------------------------------- page 3
    def start_install(self):
        self.start_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.t_start = time.time()
        for sid, r in self.rows.items():
            if r.state in ("failed", "running"):
                r.set("pending")
        self.inst.start()
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._update_progress)
        self._tick.start(1000)

    def cancel_install(self):
        if QMessageBox.question(self, APP_NAME, "Stop the installation? You can continue later; finished steps are kept.") == QMessageBox.Yes:
            self.inst.cancel()

    def _step_state(self, sid, st):
        self.rows[sid].set(st)
        self._update_progress()

    def _update_progress(self):
        total = sum(r.minutes for r in self.rows.values())
        done = 0.0
        left = 0.0
        for r in self.rows.values():
            if r.state in ("done", "skipped", "warn"):
                done += r.minutes
            elif r.state == "running" and r.t0:
                el = (time.time() - r.t0) / 60
                done += min(el, r.minutes * 0.95)
                left += max(r.minutes - el, r.minutes * 0.05)
            else:
                left += r.minutes
        self.progress.setValue(int(1000 * done / total))
        running = [r for r in self.rows.values() if r.state == "running"]
        if running:
            n = list(self.rows.values()).index(running[0]) + 1
            self.eta.setText(f"Step {n} of {len(self.rows)} · about {max(1, round(left))} min left")

    def _finished(self, ok):
        if hasattr(self, "_tick"):
            self._tick.stop()
        self.cancel_btn.setEnabled(False)
        self.start_btn.setEnabled(True)
        if ok:
            self.progress.setValue(1000)
            self.eta.setText("Finished")
            self.start_btn.setText("Next")
            self.start_btn.clicked.disconnect()
            self.start_btn.clicked.connect(lambda: (self._fill_finish(), self.go(3)))
            self._fill_finish()
            self.go(3)
        else:
            self.eta.setText("Stopped: see Details")
            self.start_btn.setText("Retry")

    def _ask_password(self):
        pw, ok = QInputDialog.getText(self, APP_NAME, "Your password (to install system packages with sudo):", QLineEdit.Password)
        self.inst.provide_password(pw if ok else None)

    # ---------------------------------------------------------------- page 4
    def _fill_finish(self, creds=None):
        try:
            creds = creds or json.loads(CRED_PATH.read_text())
        except Exception:
            creds = {}
        while self.finish_grid.count():
            w = self.finish_grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        for c, h in enumerate(("Service", "Address", "User", "Password")):
            self.finish_grid.addWidget(dd.label(h, "faint"), 0, c)
        rows = [("Application", creds.get("application", ""), "", ""),
                ("Jenkins", creds.get("jenkins", {}).get("url", ""), "admin", creds.get("jenkins", {}).get("password", "")),
                ("SonarQube", creds.get("sonarqube", {}).get("url", ""), "admin", creds.get("sonarqube", {}).get("password", "")),
                ("Grafana", creds.get("grafana", {}).get("url", ""), "admin", creds.get("grafana", {}).get("password", "")),
                ("Prometheus", creds.get("prometheus", ""), "", "")]
        for r, (name, url, user, pw) in enumerate(rows, start=1):
            self.finish_grid.addWidget(dd.label(name, "cardTitle"), r, 0)
            link = QPushButton(url)
            link.setObjectName("link")
            link.setCursor(Qt.PointingHandCursor)
            link.clicked.connect(lambda _=False, u=url: self.open(u))
            self.finish_grid.addWidget(link, r, 1, Qt.AlignLeft)
            self.finish_grid.addWidget(dd.label(user, "detail"), r, 2)
            if pw:
                box = QHBoxLayout()
                pwl = QLabel("•" * 12)
                pwl.setObjectName("mono")
                show = dd.button("Show", None, "flat")
                show.clicked.connect(lambda _=False, l=pwl, p=pw, b=show: (l.setText(p if b.text() == "Show" else "•" * 12),
                                                                          b.setText("Hide" if b.text() == "Show" else "Show")))
                copy = dd.button("Copy", lambda _=False, p=pw: QApplication.clipboard().setText(p), "flat")
                w = QWidget()
                w.setLayout(box)
                box.setContentsMargins(0, 0, 0, 0)
                box.addWidget(pwl)
                box.addWidget(show)
                box.addWidget(copy)
                box.addStretch(1)
                self.finish_grid.addWidget(w, r, 3)
        self.finish_grid.setColumnStretch(3, 1)
        note = (f"Passwords and tokens are saved in {CRED_PATH} (only your user can read it). "
                "The DevOps Dashboard is already connected to Jenkins and is in your app menu. "
                "Log out and back in once so your user can manage VMs directly.")
        self.finish_note.setText(note)

    def launch_dashboard(self):
        dest = Path(HOME) / "Applications" / "DevOps-Suite.AppImage"
        if dest.exists():
            subprocess.Popen([str(dest), "--dashboard"], env=dd.HOST_ENV, start_new_session=True)
        else:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "devops_dashboard.py")], start_new_session=True)
        QTimer.singleShot(800, self.close)

    def closeEvent(self, e):
        if self.inst.busy():
            if QMessageBox.question(self, APP_NAME, "The installation is still running. Stop it and quit? You can continue later.") != QMessageBox.Yes:
                e.ignore()
                return
            self.inst.cancel()
        super().closeEvent(e)

    # ---------------------------------------------------------------- preview (screenshots only)
    def _fill_preview(self, which):
        demo = [("ok", "Operating system", "Ubuntu 24.04.3 LTS"), ("ok", "Virtualization", "KVM is available"),
                ("ok", "Memory", "16 GB · the VM gets 10 GB"), ("ok", "Processor", "8 cores"),
                ("ok", "Disk space", "212 GB free in your home folder · 60 GB needed"), ("ok", "Internet", "Connected"),
                ("ok", "Administrator access", "You'll be asked for your password once, to install system packages")]
        self._show_checks(demo)
        self.dh_user.setText("student42")
        self.dh_token.setText("dckr_pat_xxxxxxxxxxxxxxxxxxxx")
        states = ["done"] * 4 + ["running"] + ["pending"] * 9
        for (sid, r), st in zip(self.rows.items(), states):
            if st == "running":
                r.t0 = time.time() - 70
            r.set(st)
            if st == "done":
                r.time.setText(["2m 41s", "1m 52s", "4s", "18m 06s"][list(self.rows).index(sid)])
        for ln in ("━━ DevOps Setup 1.0.0 · 2026-12-27 19:40", "", "▸ Install system packages", "  Ubuntu will ask for your password (once)",
                   "  Updating package lists", "  Installing KVM, libvirt and build tools", "  Host packages ready: Vagrant 2.4.9",
                   "  ✓ Install system packages (161s)", "", "▸ Create the Ubuntu VM", "  ==> default: Machine booted and ready!",
                   "  ✓ Create the Ubuntu VM (1086s)", "", "▸ Start Kubernetes", "  * Starting \"minikube\" primary control-plane node",
                   "  * Pulling base image v0.0.48 ..."):
            self._log(ln)
        self.start_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self._update_progress()
        self._fill_finish({"application": "http://192.168.56.10:8081",
                           "jenkins": {"url": "http://192.168.56.10:8080", "password": "x"},
                           "sonarqube": {"url": "http://192.168.56.10:9000", "password": "x"},
                           "grafana": {"url": "http://192.168.56.10:3000", "password": "x"},
                           "prometheus": "http://192.168.56.10:9090"})
        self.go(which)


EXTRA_STYLE = """
#sideTitle { color: #8b93a7; font-weight: 600; }
#sideTitle[state="current"] { color: #ffffff; }
#sideTitle[state="done"] { color: #c7ccd8; }
#stepNum { border-radius: 13px; background: #1d212c; color: #8b93a7; font-weight: 700; font-size: 12px; }
#stepNum[state="current"] { background: #4c7dff; color: #ffffff; }
#stepNum[state="done"] { background: #12301c; color: #56d364; }
#fieldLabel { color: #c7ccd8; }
#stepRow { border-radius: 8px; }
#stepRow[state="running"] { background: #172446; }
#stepTitle { font-weight: 600; }
#stepIcon { font-size: 14px; font-weight: 700; color: #4a5162; }
#stepIcon[state="running"] { color: #7fa2ff; }
#stepIcon[state="done"], #stepIcon[state="skipped"] { color: #56d364; }
#stepIcon[state="failed"] { color: #ff7b72; }
#stepIcon[state="warn"] { color: #e3b341; }
QProgressBar { background: #1d212c; border: none; border-radius: 4px; }
QProgressBar::chunk { background: #4c7dff; border-radius: 4px; }
QPushButton#link { background: transparent; border: none; color: #7fa2ff; padding: 0; text-align: left; }
QPushButton#link:hover { color: #a9c0ff; text-decoration: underline; }
#mono { font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; color: #c7ccd8; }
QPlainTextEdit#log { background: transparent; padding: 4px 18px 10px 18px; }
QSplitter::handle { background: transparent; }
QInputDialog, QMessageBox { background: #161920; }
"""


def main():
    args = sys.argv[1:]
    if "--dashboard" in args:
        sys.argv = [sys.argv[0]] + [a for a in args if a != "--dashboard"]
        return dd.main()
    shots = args[args.index("--screenshot") + 1] if "--screenshot" in args else None
    QApplication.setApplicationName("devops-setup")
    QApplication.setApplicationDisplayName(APP_NAME)
    QApplication.setDesktopFileName("devops-setup")
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setStyleSheet(dd.STYLE + EXTRA_STYLE)
    icon = Path(__file__).resolve().parent / "devops-dashboard.png"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    win = SetupWindow(preview=0 if shots else None)
    win.show()
    if shots:
        os.makedirs(shots, exist_ok=True)

        def snap(i=0):
            if i < 4:
                win.go(i)
                QTimer.singleShot(250, lambda: (win.grab().save(os.path.join(shots, f"setup{i}.png")), snap(i + 1)))
            else:
                app.quit()
        QTimer.singleShot(400, snap)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
