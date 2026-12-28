#!/usr/bin/env python3
"""Builds docs/DevOps-Project-Documentation.pdf from the content below and the repo's own files."""
import re
import sys
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Frame, Image, NextPageTemplate, PageBreak, PageTemplate,
    Paragraph, Preformatted, Spacer, Table, TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents

REPO = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/devops-app")
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "DevOps-Project-Documentation.pdf")

F = "/usr/share/fonts/truetype/dejavu/"
pdfmetrics.registerFont(TTFont("Sans", F + "DejaVuSans.ttf"))
pdfmetrics.registerFont(TTFont("Sans-Bold", F + "DejaVuSans-Bold.ttf"))
pdfmetrics.registerFont(TTFont("Sans-Italic", F + "DejaVuSans-Oblique.ttf"))
pdfmetrics.registerFont(TTFont("Sans-BoldItalic", F + "DejaVuSans-BoldOblique.ttf"))
pdfmetrics.registerFont(TTFont("Mono", F + "DejaVuSansMono.ttf"))
pdfmetrics.registerFont(TTFont("Mono-Bold", F + "DejaVuSansMono-Bold.ttf"))
from reportlab.pdfbase.pdfmetrics import registerFontFamily  # noqa: E402
registerFontFamily("Sans", normal="Sans", bold="Sans-Bold", italic="Sans-Italic", boldItalic="Sans-BoldItalic")

INK = colors.HexColor("#1F2328")
MUTED = colors.HexColor("#57606A")
ACCENT = colors.HexColor("#2E5BD8")
RULE = colors.HexColor("#D0D7DE")
CODEBG = colors.HexColor("#F6F8FA")
HEADBG = colors.HexColor("#EEF2FB")

body = ParagraphStyle("body", fontName="Sans", fontSize=10, leading=14.6, textColor=INK, spaceAfter=7, alignment=TA_LEFT)
small = ParagraphStyle("small", parent=body, fontSize=8.6, leading=12, textColor=MUTED, spaceAfter=4)
lead = ParagraphStyle("lead", parent=body, fontSize=11, leading=16)
h1 = ParagraphStyle("h1", fontName="Sans-Bold", fontSize=18, leading=23, textColor=INK, spaceBefore=14, spaceAfter=10, keepWithNext=1)
h2 = ParagraphStyle("h2", fontName="Sans-Bold", fontSize=12.5, leading=17, textColor=INK, spaceBefore=12, spaceAfter=6, keepWithNext=1)
h3 = ParagraphStyle("h3", fontName="Sans-Bold", fontSize=10.5, leading=14, textColor=ACCENT, spaceBefore=8, spaceAfter=4, keepWithNext=1)
bullet = ParagraphStyle("bullet", parent=body, leftIndent=14, bulletIndent=3, spaceAfter=3.5)
cell = ParagraphStyle("cell", parent=body, fontSize=8.6, leading=11.6, spaceAfter=0)
cellb = ParagraphStyle("cellb", parent=cell, fontName="Sans-Bold")
code = ParagraphStyle("code", fontName="Mono", fontSize=7.5, leading=9.9, textColor=INK, backColor=CODEBG,
                      borderPadding=(6, 7, 6, 7), leftIndent=7, rightIndent=7, spaceBefore=4, spaceAfter=10)
caption = ParagraphStyle("caption", parent=small, spaceBefore=2, spaceAfter=10)


def P(text, style=body):
    return Paragraph(text, style)


def B(items):
    return [Paragraph(t, bullet, bulletText="•") for t in items]


def C(text):
    """Inline code."""
    return f'<font face="Mono" size="8.8">{escape(text)}</font>'


def code_block(text, max_len=104):
    return Preformatted(text.rstrip("\n"), code, maxLineLength=max_len, newLineChars="  ")


def file_excerpt(rel, start=None, end=None):
    text = (REPO / rel).read_text()
    text = re.sub(r'(PASSWORD:\s*)"[^"]*"', r'\1"<redacted>"', text)   # never print secrets
    lines = text.splitlines()
    sel = lines[(start - 1 if start else 0):(end if end else None)]
    return code_block(textwrap.dedent("\n".join(sel)))


def tbl(rows, widths, header=True, mono_cols=()):
    data = []
    for r, row in enumerate(rows):
        out = []
        for c, val in enumerate(row):
            if r == 0 and header:
                out.append(Paragraph(val, cellb))
            elif c in mono_cols:
                out.append(Paragraph(f'<font face="Mono" size="8">{escape(val)}</font>', cell))
            else:
                out.append(Paragraph(val, cell))
        data.append(out)
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0, hAlign="LEFT")
    st = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
          ("TOPPADDING", (0, 0), (-1, -1), 4.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
          ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5)]
    if header:
        st += [("BACKGROUND", (0, 0), (-1, 0), HEADBG), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT)]
    t.setStyle(TableStyle(st))
    return t


class Doc(BaseDocTemplate):
    def __init__(self, path):
        super().__init__(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=22 * mm,
                         bottomMargin=20 * mm, title="DevOps CI/CD Project: Technical Documentation",
                         author="Malek Ben Sassi", subject="Architecture, code and operation of the DevOps project")
        fr = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="f")
        self.addPageTemplates([PageTemplate("cover", [fr], onPage=self._cover),
                               PageTemplate("main", [fr], onPage=self._page)])
        self._h = 0

    def beforeDocument(self):
        self._h = 0   # same bookmark keys on every multiBuild pass

    def afterFlowable(self, f):
        if isinstance(f, Paragraph) and f.style.name in ("h1", "h2"):
            text = f.getPlainText()
            level = 0 if f.style.name == "h1" else 1
            key = f"h{self._h}"
            self._h += 1
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(text, key, level=level)
            self.notify("TOCEntry", (level, text, self.page, key))

    def _cover(self, c, d):
        c.saveState()
        c.setFillColor(ACCENT)
        c.rect(0, A4[1] - 10 * mm, A4[0], 10 * mm, stroke=0, fill=1)
        c.restoreState()

    def _page(self, c, d):
        c.saveState()
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.line(self.leftMargin, A4[1] - 14 * mm, A4[0] - self.rightMargin, A4[1] - 14 * mm)
        c.setFont("Sans", 8)
        c.setFillColor(MUTED)
        c.drawString(self.leftMargin, A4[1] - 12 * mm, "DevOps CI/CD Project · Technical documentation")
        c.drawRightString(A4[0] - self.rightMargin, 12 * mm, f"{d.page}")
        c.drawString(self.leftMargin, 12 * mm, "github.com/Malek720/devops-app")
        c.restoreState()


def build():
    s = []
    W = 170 * mm

    # ------------------------------------------------------------------ cover
    s += [Spacer(1, 52 * mm),
          P("DevOps CI/CD Project", ParagraphStyle("t", parent=h1, fontSize=30, leading=36, spaceAfter=8)),
          P("Technical documentation: architecture, code and operation",
            ParagraphStyle("st", parent=lead, fontSize=14, leading=20, textColor=MUTED, spaceAfter=30)),
          tbl([["Author", "Malek Ben Sassi"],
               ["Repository", "https://github.com/Malek720/devops-app"],
               ["Version", "Release v1.0.0 · commit a13ac05"],
               ["Date", "28 December 2026"]], [35 * mm, 120 * mm], header=False),
          Spacer(1, 28 * mm),
          P("A Spring Boot and Angular application backed by MySQL, built and tested with Maven, analysed by "
            "SonarQube, packaged as Docker images on Docker Hub, deployed to Kubernetes (Minikube) by Jenkins, "
            "monitored with Prometheus and Grafana, and run inside a reproducible Ubuntu VM created by Vagrant. "
            "Two desktop apps complete it: the DevOps Dashboard to operate and demonstrate the project, and "
            "DevOps Setup to install it on a new computer automatically.", lead),
          NextPageTemplate("main"), PageBreak()]

    # ------------------------------------------------------------------ contents
    toc = TableOfContents()
    toc.levelStyles = [ParagraphStyle("toc0", fontName="Sans-Bold", fontSize=10, leading=15, leftIndent=0, spaceBefore=5),
                       ParagraphStyle("toc1", fontName="Sans", fontSize=9, leading=12.5, leftIndent=14, textColor=MUTED)]
    toc.dotsMinLevel = 0
    s += [P("Contents", ParagraphStyle("ct", parent=h1)), toc, PageBreak()]

    # ------------------------------------------------------------------ 1
    s += [P("1. Introduction", h1),
          P("This project implements a complete DevOps workflow: every change pushed to GitHub is built, tested, "
            "checked for quality, packaged, deployed and monitored without any manual step. It follows the reference "
            "architecture of the assignment and maps each of its twelve components to a concrete, working piece of "
            "the setup.", lead),
          P("Component map", h2),
          tbl([["Component", "Role in the project", "Where it runs"],
               ["Vagrant", "Creates the reproducible Ubuntu VM from <i>infra/Vagrantfile</i>", "Host (Ultramarine/Fedora or Ubuntu)"],
               ["Ubuntu", "Operating system of the VM that runs every CI/CD tool", "KVM/libvirt VM, 192.168.56.10"],
               ["Maven", "Compiles the backend, runs its tests, packages the jar, runs the Sonar scanner", "VM, used by Jenkins"],
               ["Jenkins", "CI/CD server: pulls the code and runs the 7-stage pipeline", "VM, systemd service, port 8080"],
               ["SonarQube", "Static code analysis and Quality Gate", "VM, Docker container, port 9000"],
               ["Docker Hub", "Stores the backend and frontend images", "Cloud (hub.docker.com)"],
               ["Spring", "Backend REST API (Spring Boot 4.2, Java 21)", "Kubernetes pods (2–4)"],
               ["Angular", "Frontend single-page app (Angular 22), served by nginx", "Kubernetes pods (2)"],
               ["MySQL", "Database (MySQL 8.4) with a persistent volume", "Kubernetes pod (1)"],
               ["Kubernetes", "Orchestrates, scales and heals the containers", "Minikube in the VM"],
               ["Minikube", "Single-node Kubernetes cluster for learning and tests", "VM, Docker driver"],
               ["Prometheus + Grafana", "Collect and visualise metrics", "Kubernetes, namespace monitoring"]],
              [32 * mm, 85 * mm, 53 * mm]),
          Spacer(1, 6),
          P("Beyond the required components, the repository contains two desktop applications written for this project: "
            "the <b>DevOps Dashboard</b>, a control panel that starts, checks and demonstrates every service, and "
            "<b>DevOps Setup</b>, an unattended installer that reproduces the whole environment on a new Ubuntu machine."),
          PageBreak()]

    # ------------------------------------------------------------------ 2
    s += [P("2. Architecture", h1),
          P("Everything runs inside one Ubuntu VM on the developer's computer. Jenkins and SonarQube run directly in that "
            "VM; the application and the monitoring stack run in a Minikube cluster inside it. Only GitHub and Docker Hub "
            "are external."),
          Image(str(REPO / "docs/architecture.png"), width=W, height=W * 1080 / 1920),
          P("Figure 1. Architecture as built (docs/architecture.svg in the repository).", caption),
          P("End-to-end flow", h2)]
    s += B(["A developer pushes a commit to <b>GitHub</b>.",
            "<b>Jenkins</b> polls the repository every ~2 minutes, sees the commit and starts the pipeline.",
            "<b>Maven</b> compiles the backend and runs its unit tests against an in-memory H2 database.",
            "The Maven Sonar scanner sends the code to <b>SonarQube</b>; Jenkins waits for the <b>Quality Gate</b> result, "
            "which SonarQube pushes back through a webhook. A failed gate stops the pipeline.",
            "Jenkins builds the backend and frontend <b>Docker</b> images and tags them with the build number and "
            "<i>latest</i>, then pushes them to <b>Docker Hub</b>.",
            "Jenkins applies the <b>Kubernetes</b> manifests with the new tag; Minikube pulls the images and performs a "
            "rolling update while MySQL keeps its data on a persistent volume.",
            "<b>Prometheus</b> scrapes the backend's metrics every 15 seconds and <b>Grafana</b> displays them."])
    s += [P("Network and ports", h2),
          P("The VM has a fixed private address, 192.168.56.10, reachable from the host. Minikube's own network "
            "(192.168.49.0/24) exists only inside the VM, so the services running in the cluster are exposed to the "
            "host through kubectl port-forwards bound to the VM's address."),
          tbl([["Service", "Address from the host", "How it is exposed"],
               ["Jenkins", "http://192.168.56.10:8080", "Listens directly in the VM"],
               ["SonarQube", "http://192.168.56.10:9000", "Docker port mapping 9000:9000 in the VM"],
               ["Application", "http://192.168.56.10:8081", "port-forward to svc/frontend (also NodePort 30080 inside the VM)"],
               ["Grafana", "http://192.168.56.10:3000", "port-forward to svc/monitoring-grafana"],
               ["Prometheus", "http://192.168.56.10:9090", "port-forward to svc/monitoring-kube-prometheus-prometheus"],
               ["Kubernetes API", "192.168.49.2:8443 (VM only)", "Used by kubectl and Jenkins"]],
              [28 * mm, 55 * mm, 87 * mm], mono_cols=(1,)),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 3
    s += [P("3. Repository layout", h1),
          P("The repository holds the application, its infrastructure and its pipeline as code, so the whole system can "
            "be rebuilt from a clone."),
          tbl([["Path", "Contents"],
               ["backend/", "Spring Boot API: pom.xml, Java sources, test configuration, Dockerfile, Maven wrapper"],
               ["frontend/", "Angular app, nginx.conf (serves the app and proxies /api), multi-stage Dockerfile"],
               ["k8s/", "Kubernetes manifests: namespace, MySQL, backend (with HPA), frontend, ServiceMonitor"],
               ["infra/", "Vagrantfile and provision.sh: the Ubuntu VM and every tool installed in it"],
               ["Jenkinsfile", "The declarative CI/CD pipeline (7 stages)"],
               ["docs/", "Architecture slide (SVG and PNG), demo script (DEMO.md) and this document"],
               ["dashboard/", "DevOps Dashboard and DevOps Setup (Python + Qt), AppImage build script, README"],
               ["README.md", "Overview, quick start and troubleshooting"],
               [".gitignore", "Build output, dependencies, IDE folders and infra/local.yml"]],
              [32 * mm, 138 * mm], mono_cols=(0,)),
          Spacer(1, 6),
          P("Compiled applications (the two AppImages) are not committed: they are attached to the GitHub release "
            "<i>v1.0.0</i>, which also offers the source code as an archive."),
          ]

    # ------------------------------------------------------------------ 4
    s += [CondPageBreak(90 * mm), P("4. Infrastructure: Vagrant and the Ubuntu VM", h1),
          P("The VM is defined as code. <i>vagrant up</i> creates it on KVM through libvirt and runs <i>provision.sh</i> on "
            "first boot, so every team member gets an identical environment."),
          P("Vagrantfile", h2),
          file_excerpt("infra/Vagrantfile", 5),
          P("Design decisions", h3)]
    s += B(["<b>libvirt instead of VMware.</b> The reference diagram shows VMware; on Linux the native, free equivalent is "
            "KVM through libvirt, used with the <i>vagrant-libvirt</i> plugin.",
            f"<b>{C('qemu_use_session = false')}.</b> Fedora's vagrant-libvirt defaults to a per-user libvirt session, which "
            "cannot create private networks. The system connection is required for the fixed 192.168.56.10 address.",
            "<b>alvistack/ubuntu-24.04 box.</b> Canonical publishes no libvirt boxes for 24.04; the cloud-image box hung at "
            "boot under libvirt, while alvistack boots reliably and includes the vagrant user.",
            "<b>Synced folder disabled.</b> Nothing from the host is needed inside the VM, and it avoids NFS setup.",
            f"<b>{C('infra/local.yml')}.</b> Optional, uncommitted overrides of memory, CPUs, disk and IP, so a 12 GB laptop "
            "can run an 8 GB VM without editing the shared Vagrantfile. DevOps Setup writes it automatically."])
    s += [P("provision.sh", h2),
          P("The provisioning script runs once as root inside the VM. The full listing is in Appendix B."),
          tbl([["Part", "What it does"],
               ["Disk", "Grows the root partition and filesystem to the full virtual disk (growpart, resize2fs)"],
               ["Base tools", "Installs curl, git, OpenJDK 21 and Maven from Ubuntu's repositories"],
               ["Docker Engine", "Adds Docker's apt repository, installs Docker Engine, Buildx and Compose; adds vagrant to the docker group"],
               ["Jenkins LTS", "Adds the Jenkins repository (2026 signing key), installs Jenkins, adds jenkins to the docker group"],
               ["kubectl, Minikube, Helm", "Downloads the latest stable binaries to /usr/local/bin"],
               ["Kernel settings", "vm.max_map_count=524288 and fs.file-max=131072, required by SonarQube's Elasticsearch"]],
              [36 * mm, 134 * mm]),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 5
    s += [P("5. The application", h1),
          P("The application is intentionally small: its purpose is to exercise the pipeline end to end, with a real "
            "database write and read behind every request."),
          P("5.1 Backend: Spring Boot", h2),
          P("Spring Boot 4.2 on Java 21, generated with Spring Initializr. Dependencies: Web MVC, Data JPA, Actuator, the "
            "MySQL driver and the Micrometer Prometheus registry; H2 is added with test scope."),
          P("Domain, repository and REST controller", h3),
          file_excerpt("backend/src/main/java/com/example/backend/Item.java", 3),
          file_excerpt("backend/src/main/java/com/example/backend/ItemRepository.java", 3),
          file_excerpt("backend/src/main/java/com/example/backend/ItemController.java", 3),
          P(f"{C('Item')} is a JPA entity with a generated id and a name. {C('ItemRepository')} extends "
            f"{C('JpaRepository')}, so Spring Data generates the queries. {C('ItemController')} exposes "
            f"{C('GET /api/items')} (all items) and {C('POST /api/items')} (create one) and receives the repository by "
            "constructor injection."),
          P("Configuration", h3),
          file_excerpt("backend/src/main/resources/application.properties"),
          tbl([["Property", "Purpose"],
               ["spring.datasource.*", "Database location and login, read from the DB_HOST, DB_NAME, DB_USER and DB_PASSWORD "
                                       "environment variables that Kubernetes injects from the MySQL Secret"],
               ["ddl-auto=update", "Hibernate creates and updates the item table automatically"],
               ["exposure.include", "Publishes /actuator/health, /actuator/info and /actuator/prometheus"],
               ["probes.enabled", "Adds /actuator/health/liveness and /readiness for the Kubernetes probes"],
               ["metrics.tags.application", "Adds application=\"backend\" to every metric, used by the Grafana dashboard"]],
              [42 * mm, 128 * mm], mono_cols=(0,)),
          P("Tests without MySQL", h3),
          P(f"The test classpath has its own {C('application.properties')} pointing to an in-memory H2 database in MySQL "
            "mode, so the Spring context test runs in Jenkins without any database server:"),
          file_excerpt("backend/src/test/resources/application.properties"),
          P("Container image", h3),
          file_excerpt("backend/Dockerfile"),
          P("Jenkins builds the jar with Maven first, so the image only copies it onto a Java 21 runtime (JRE) image, "
            "which keeps it small."),
          P("5.2 Frontend: Angular and nginx", h2),
          P("Angular 22, generated with the Angular CLI. The page is still the CLI's starter page with the title "
            "<i>Frontend</i>; the demo changes this title to show a deployment. The important part for the architecture is "
            "how it is served:"),
          file_excerpt("frontend/nginx.conf"),
          P(f"nginx serves the compiled app and forwards every {C('/api/')} request to the Kubernetes Service named "
            f"{C('backend')}. The browser therefore talks to a single origin and needs no CORS configuration. "
            f"{C('try_files')} sends unknown paths to index.html so Angular's router can handle them."),
          file_excerpt("frontend/Dockerfile"),
          P("The multi-stage build compiles the app with Node 22 and copies only the static files into a small nginx image; "
            "Node never reaches production."),
          P("5.3 API reference", h2),
          tbl([["Method and path", "Description", "Example response"],
               ["GET /api/items", "List every item stored in MySQL", '[{"id":1,"name":"first item"}]'],
               ["POST /api/items", "Create an item; body {\"name\": \"…\"}", '{"id":2,"name":"demo item"}'],
               ["GET /actuator/health", "Overall health, used by Kubernetes probes", '{"status":"UP"}'],
               ["GET /actuator/prometheus", "Metrics in Prometheus text format", "jvm_memory_used_bytes{…} 2.7E7"]],
              [42 * mm, 68 * mm, 60 * mm], mono_cols=(0, 2)),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 6
    s += [P("6. CI/CD pipeline: Jenkins", h1),
          P("The pipeline is a declarative Jenkinsfile stored in the repository (full listing in Appendix A). Jenkins runs "
            "it on its built-in node inside the VM, using the VM's Maven, JDK, Docker and kubectl."),
          P("Jenkins configuration", h2),
          tbl([["Item", "Value", "Used by"],
               ["Plugins", "Pipeline, Git, Credentials Binding, Timestamper, SonarQube Scanner, Pipeline Graph/Stage View", "The whole pipeline"],
               ["Credential dockerhub-creds", "Docker Hub username + access token (Read & Write)", "Push stage"],
               ["Credential sonar-token", "SonarQube Global Analysis Token (secret text)", "SonarQube stage"],
               ["SonarQube server sonarqube", "http://localhost:9000 with sonar-token", "withSonarQubeEnv"],
               ["Job devops-app", "Pipeline script from SCM, branch */main, script path Jenkinsfile", "—"],
               ["Cluster access", "/var/lib/jenkins/.kube/config: self-contained Minikube kubeconfig", "Deploy stage"]],
              [42 * mm, 88 * mm, 40 * mm]),
          P("Stages", h2),
          tbl([["#", "Stage", "What happens"],
               ["1", "Checkout", "Fetches the commit that triggered the build"],
               ["2", "Build & test backend", "mvn -B clean verify: compile, unit tests, jar; JUnit results are published in Jenkins"],
               ["3", "SonarQube analysis", "Runs the Sonar Maven plugin inside withSonarQubeEnv, which injects the server URL and token"],
               ["4", "Quality Gate", "waitForQualityGate abortPipeline: true, with a 5-minute timeout; resumed by SonarQube's webhook"],
               ["5", "Build Docker images", "Builds backend and frontend, each tagged with the build number and latest"],
               ["6", "Push to Docker Hub", "Logs in with dockerhub-creds (password via stdin), pushes 4 tags, logs out"],
               ["7", "Deploy to Kubernetes", "Fills in the image placeholders, applies k8s/ and waits for the three rollouts"]],
              [8 * mm, 40 * mm, 122 * mm]),
          P("Key techniques", h2),
          P("Image naming per user", h3),
          file_excerpt("Jenkinsfile", 4, 11),
          P(f"{C('DOCKERHUB_USER')} is a global Jenkins variable set by DevOps Setup, so each team member's Jenkins pushes to "
            "their own Docker Hub account. Without it the original account is used."),
          P("Deployment with placeholders", h3),
          file_excerpt("Jenkinsfile", 72, 82),
          P(f"The manifests in Git contain {C('YOUR_DOCKERHUB_USER')} and {C('IMAGE_TAG')}. Jenkins replaces them in its "
            "workspace copy only, so the repository stays generic and every deployment references an exact, immutable tag: "
            "the running version is always known and any previous build can be redeployed. Rollout timeouts are generous "
            "(600 s) because the first start pulls the MySQL image and initialises its database."),
          P("Triggers", h3),
          P(f"GitHub cannot reach a VM on a private address, so {C('pollSCM(\"H/2 * * * *\")')} makes Jenkins check for new "
            "commits about every two minutes; the H spreads the checks over time. With a public Jenkins or a tunnel, a GitHub "
            "webhook would trigger builds instantly."),
          P("Quality Gate feedback loop", h3),
          P("After the analysis, SonarQube calls http://192.168.56.10:8080/sonarqube-webhook/ with the gate status, which "
            "resumes the waiting stage. Recent SonarQube versions refuse webhooks to private addresses, so 192.168.56.10 is "
            "added to <i>sonar.validateWebhooks.allowedAddresses</i>."),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 7
    s += [P("7. Kubernetes on Minikube", h1),
          P(f"Minikube runs with the Docker driver inside the VM ({C('--cpus=4 --memory=6g --disk-size=40g')} on a 16 GB host) "
            "and the metrics-server add-on, which the autoscaler needs. The application lives in the <i>devops</i> "
            "namespace."),
          tbl([["Manifest", "Objects", "Highlights"],
               ["namespace.yaml", "Namespace devops", "Isolates the application"],
               ["mysql.yaml", "Secret, PersistentVolumeClaim (2 GiB), Deployment, Service",
                "Recreate strategy (one writer on the volume), TCP readiness probe on 3306, credentials from the Secret"],
               ["backend.yaml", "Deployment (2 replicas), Service, HorizontalPodAutoscaler",
                "DB settings from the Secret, CPU/memory requests and limits, readiness and liveness probes, HPA 2–4 pods at 70 % CPU"],
               ["frontend.yaml", "Deployment (2 replicas), Service (NodePort 30080)", "HTTP readiness probe on /"],
               ["servicemonitor.yaml", "ServiceMonitor", "Tells Prometheus to scrape /actuator/prometheus every 15 s"]],
              [32 * mm, 56 * mm, 82 * mm], mono_cols=(0,)),
          P("Backend deployment", h2),
          file_excerpt("k8s/backend.yaml", 1, 37),
          P("How the platform features are used", h2)]
    s += B(["<b>Rolling updates.</b> A new image tag creates new pods; old ones stop only when the new ones pass their "
            "readiness probe, so a deployment causes no downtime.",
            "<b>Self-healing.</b> Deleting pods (or a crash) leaves the Deployment below its desired count; Kubernetes "
            "recreates them within seconds. Liveness probes restart a hung backend.",
            "<b>Scaling.</b> The HPA adds backend pods when average CPU passes 70 % of the request (250m) and removes "
            "them after a cool-down; any Deployment can also be scaled with kubectl scale. Spring Boot's start-up CPU "
            "spike briefly scales the backend to 4 pods after a restart; this is expected.",
            "<b>Persistence.</b> MySQL's data lives on the PVC, so it survives pod replacements and redeployments.",
            "<b>Service discovery.</b> The backend reaches MySQL at <i>mysql:3306</i> and nginx reaches the backend at "
            "<i>backend:8080</i> through Kubernetes DNS."])
    s += [P("Jenkins access to the cluster", h3),
          P(f"{C('kubectl config view --flatten --minify')} exports a kubeconfig with the certificates embedded. It is copied "
            "to /var/lib/jenkins/.kube/config (mode 600), so the jenkins user can deploy without access to the vagrant "
            "user's files. It must be refreshed after <i>minikube delete</i>."),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 8
    s += [P("8. Monitoring: Prometheus and Grafana", h1),
          P("The <i>kube-prometheus-stack</i> Helm chart installs the Prometheus Operator, Prometheus, Grafana, "
            "kube-state-metrics and node-exporter in the <i>monitoring</i> namespace, with ready-made Kubernetes dashboards."),
          code_block("helm install monitoring prometheus-community/kube-prometheus-stack \\\n"
                     "  --namespace monitoring --create-namespace \\\n"
                     "  --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false \\\n"
                     "  --set alertmanager.enabled=false \\\n"
                     "  --set grafana.adminPassword='<password>'"),
          P("serviceMonitorSelectorNilUsesHelmValues=false lets Prometheus pick up ServiceMonitors from every namespace, "
            "including <i>devops</i>; Alertmanager is disabled to save memory."),
          P("From the backend to a graph", h2)]
    s += B(["Micrometer, through Actuator, exposes JVM, HTTP, Tomcat and HikariCP metrics at /actuator/prometheus.",
            "The ServiceMonitor selects the Service labelled app=backend and its port named http; Prometheus discovers "
            "every backend pod behind it and scrapes each one every 15 seconds.",
            "Each metric carries application=\"backend\" (from application.properties) plus pod, instance and namespace "
            "labels.",
            "Grafana's JVM (Micrometer) dashboard, ID 4701, filters on application and instance."])
    s += [file_excerpt("k8s/servicemonitor.yaml"),
          P("Useful queries", h3),
          tbl([["PromQL", "Shows"],
               ['up{namespace="devops"}', "1 for every backend pod Prometheus can scrape"],
               ['sum by (uri) (rate(http_server_requests_seconds_count{application="backend"}[1m]))', "Requests per second for each endpoint"],
               ['jvm_memory_used_bytes{application="backend", area="heap"}', "Heap use per pod"]],
              [105 * mm, 65 * mm], mono_cols=(0,)),
          P("Two Grafana details matter in practice. A dashboard imported from grafana.com through the UI can reference a "
            "missing ${DS_PROMETHEUS} variable, which shows as red warnings until the variable is added. And pods get new "
            "IP addresses when they are replaced, so a dashboard pinned to one instance goes blank; enabling the "
            "<i>All</i> option on the instance variable avoids this. DevOps Setup applies both fixes when it imports the "
            "dashboard."),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 9
    s += [P("9. DevOps Dashboard", h1),
          P("A desktop control panel that replaces the commands used to operate and demonstrate the project. It is written "
            "in Python with Qt (PySide6) in a single file, dashboard/devops_dashboard.py, and shipped as an AppImage that "
            "runs on any x86-64 Linux with glibc 2.28 or newer, on Wayland or X11."),
          P("Pages", h2),
          tbl([["Page", "Functions"],
               ["Overview", "Status cards for the VM, Minikube, Jenkins, SonarQube, the application, Prometheus, Grafana and the "
                            "port-forwards, each with Start, Stop and Open; Start everything and Stop everything; latest pipeline run"],
               ["Demo", "Test the API (POST then GET through nginx, Spring and MySQL), traffic generator, frontend scaling, "
                        "self-healing, rolling restart of the backend, push a demo change, trigger a Jenkins build, quick links"],
               ["Pods", "Live pod table per namespace and the backend autoscaler's state"],
               ["Settings", "Folders, VM IP, Minikube flags, Jenkins job, user and API token, refresh interval, auto-reconnect"],
               ["Activity", "Streams the output of every command; a running task can be cancelled"]],
              [24 * mm, 146 * mm]),
          P("Internal structure", h2),
          tbl([["Class", "Responsibility"],
               ["Config", "Settings in ~/.config/devops-dashboard/config.json (mode 600)"],
               ["Shell", "Runs commands on the host and in the VM. Reads Vagrant's SSH key once from vagrant ssh-config and "
                         "keeps one multiplexed SSH connection (ControlMaster), so a status check takes well under a "
                         "second; falls back to vagrant ssh -c"],
               ["StatusCollector", "Every 8 s: parallel HTTP probes of each service plus one SSH call that returns Minikube, "
                                   "Jenkins, SonarQube, port-forward, autoscaler and pod state"],
               ["JobRunner", "Runs one multi-step task at a time in a background thread and streams its output"],
               ["Traffic", "Background loop sending GET /api/items at a chosen rate, with success, error and latency counts"],
               ["MainWindow", "Builds the pages and maps the collected status to card states and texts"]],
              [32 * mm, 138 * mm], mono_cols=(0,)),
          P("Design details", h2)]
    s += B(["<b>Port-forwards that survive deploys.</b> A kubectl port-forward targets one pod and dies when that pod is "
            "replaced. When a forward is missing while Minikube runs, the dashboard restarts the forwards automatically.",
            "<b>Process matching.</b> The forwards are stopped with pkill on the pattern kubectl[ ].*port-forward. The script "
            "builds its own commands from variables so its command line never matches the pattern; an early version killed "
            "its own shell (SSH exit code 255).",
            "<b>Thread safety.</b> Background work never touches widgets: results are sent to the UI thread through a "
            "queued Qt signal (on_ui).",
            "<b>Clean environment for host tools.</b> Inside the AppImage, the bundled library paths are removed before "
            "running vagrant, ssh or git, so those tools use the system's libraries.",
            "<b>Session groups.</b> Right after installation, a new libvirt group membership is not yet active; Vagrant "
            "commands then run through sg libvirt."])
    s += [P("Packaging", h3),
          P("dashboard/build-appimage.sh bundles a portable Python 3.12 (python-build-standalone via uv) with PySide6 6.7 "
            "(manylinux_2_28 wheels), removes unused Qt modules (QML, Quick, PDF, Network, SVG…), adds a fallback "
            "libxcb-cursor used only when the system lacks it, and packs the result with appimagetool: about 55 MB."),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 10
    s += [P("10. DevOps Setup: unattended installer", h1),
          P("DevOps Setup reproduces the whole environment on a new Ubuntu computer. The user enters a Docker Hub username "
            "and access token (the only input; accounts and tokens must be created by their owner) and their password "
            "once for system packages. Everything else runs unattended in about 45–60 minutes. It lives in "
            "dashboard/devops_setup.py and reuses the dashboard's code; one AppImage contains both apps."),
          P("Installation steps", h2),
          tbl([["#", "Step", "How"],
               ["1", "System packages", "One root script through pkexec: KVM, libvirt, build tools, Vagrant from HashiCorp's apt repository; adds the user to libvirt and kvm"],
               ["2", "vagrant-libvirt plugin", "vagrant plugin install, retried with explicit libvirt paths if the build fails"],
               ["3", "Project", "git clone; writes infra/local.yml sized to the computer's RAM (10, 8 or 6 GB VM)"],
               ["4", "VM", "vagrant up (15–25 min), then waits for SSH"],
               ["5", "Kubernetes", "minikube start with flags sized to the VM, metrics-server, kubeconfig for Jenkins"],
               ["6–7", "SonarQube", "Starts the container, waits for UP, then through its Web API: sets a generated admin "
                                    "password, allows the webhook address, creates the webhook and a Global Analysis Token"],
               ["8", "Jenkins", "Installs plugins with the Jenkins plugin manager and configures Jenkins as code (below)"],
               ["9", "Monitoring", "Helm install of kube-prometheus-stack with a generated Grafana password"],
               ["10", "Access", "Starts the three port-forwards"],
               ["11", "API token", "Creates a Jenkins API token for the dashboard (REST call with a CSRF crumb and session cookie)"],
               ["12", "First pipeline", "Triggers the job, follows its stages and waits for SUCCESS; shows the log tail on failure"],
               ["13", "Grafana", "Downloads dashboard 4701, binds it to the Prometheus data source, enables All instances, saves it with uid jvm-micrometer"],
               ["14", "Apps", "Writes the dashboard's settings, saves credentials (mode 600), installs the AppImage and app-menu entries"]],
              [10 * mm, 32 * mm, 128 * mm]),
          P("Jenkins Configuration as Code", h2),
          P("Instead of clicking through the setup wizard, the installer disables it "
            "(-Djenkins.install.runSetupWizard=false) and points Jenkins to a generated casc.yaml. Its structure:"),
          code_block('jenkins:\n'
                     '  securityRealm:\n    local:\n      users:\n        - id: "admin"\n          password: "<generated>"\n'
                     '  authorizationStrategy:\n    loggedInUsersCanDoAnything: { allowAnonymousRead: false }\n'
                     '  globalNodeProperties:\n    - envVars: { env: [ { key: "DOCKERHUB_USER", value: "<user>" } ] }\n'
                     'unclassified:\n  location: { url: "http://192.168.56.10:8080/" }\n'
                     '  sonarGlobalConfiguration:\n    installations:\n'
                     '      - { name: "sonarqube", serverUrl: "http://localhost:9000", credentialsId: "sonar-token" }\n'
                     'credentials:\n  system:\n    domainCredentials:\n      - credentials:\n'
                     '          - usernamePassword: { id: "dockerhub-creds", username: "<user>", password: "<token>" }\n'
                     '          - string: { id: "sonar-token", secret: "<sonar token>" }\n'
                     'jobs:\n  - script: pipelineJob(\'devops-app\') { … cpsScm … branch(\'*/main\') … }'),
          P("Reliability", h2)]
    s += B(["<b>Resumable.</b> Inputs, generated secrets and finished steps are kept in setup-state.json; after a failure "
            "the user fixes the cause and presses Retry, and completed steps are skipped.",
            "<b>Idempotent steps.</b> Re-running a step is safe: existing containers are started rather than recreated, an "
            "existing webhook is not duplicated, and the SonarQube password is changed only if it is still the default.",
            "<b>Secrets.</b> Passwords are generated (letters, digits and dashes: they satisfy SonarQube's rules and are safe "
            "in YAML, JSON and shells), stored only in files readable by the user, and shown once on the last page.",
            "<b>Verification first.</b> Before anything is installed, the computer is checked (Ubuntu, KVM, RAM, CPU, disk, "
            "internet, administrator access) and the Docker Hub token and repository are validated online."])
    s += [CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 11
    s += [P("11. Operating the project", h1),
          P("Daily start and stop", h2),
          code_block("# start (host)\ncd ~/devops-project/infra && vagrant up && vagrant ssh\n"
                     "# start (VM)\nminikube start --driver=docker --cpus=4 --memory=6g --disk-size=40g\n~/forward.sh\n\n"
                     "# stop\nminikube stop && exit\nvagrant halt"),
          P("In the DevOps Dashboard these are the Start everything and Stop everything buttons. Stopping Minikube before "
            "halting the VM matters: an unclean stop makes MySQL repair its files on the next start, which can exceed "
            "Jenkins' rollout timeout."),
          P("Demonstration", h2),
          P("docs/DEMO.md is a 12-minute script built around one live change: edit the page title, push, and follow it through "
            "Jenkins, SonarQube, Docker Hub, the rolling update and Grafana, then show scaling and self-healing. The "
            "Dashboard's Demo page performs each of these actions in one click."),
          P("Troubleshooting: problems met while building the project", h2),
          tbl([["Symptom", "Cause", "Fix"],
               ["Network 192.168.56.10 is not available", "Fedora's vagrant-libvirt used the user session", "lv.qemu_use_session = false"],
               ["VM stuck at Booting from Hard Disk", "cloud-image box incompatible with libvirt here", "alvistack/ubuntu-24.04 box"],
               ["SonarQube refuses the webhook URL", "Webhooks to private addresses are blocked", "Allowed addresses: 192.168.56.10"],
               ["release version 21 not supported", "Host Maven used Java 17", "Install JDK 21 and select it"],
               ["Deploy stage timed out on MySQL", "First image pull + database initialisation > 180 s", "Rollout timeouts of 600 s"],
               ["Grafana panels show red warnings", "Missing DS_PROMETHEUS variable", "Add the variable, or import through the API"],
               ["Grafana panels show N/A", "Instance pinned to a pod that was replaced", "Pick a current instance or enable All"],
               ["Port-forwards stop after a deploy", "A forward targets one pod", "Dashboard reconnects automatically"],
               ["Backend shows 4 pods after start-up", "HPA reacts to Spring's start-up CPU", "Expected; returns to 2 after ~5 min"]],
              [52 * mm, 60 * mm, 58 * mm]),
          CondPageBreak(80 * mm)]

    # ------------------------------------------------------------------ 12
    s += [P("12. Security considerations", h1),
          P("The project is a local lab, so some shortcuts are acceptable, but they are worth stating clearly."),
          tbl([["Topic", "Current state", "Recommended for real use"],
               ["Pipeline credentials", "Docker Hub and SonarQube tokens stored as Jenkins credentials and masked in logs; "
                                        "Docker Hub is accessed with a token, never the account password", "Keep; rotate tokens periodically"],
               ["MySQL password", "Kubernetes Secret committed in k8s/mysql.yaml", "Create the Secret out of band or use a secret manager"],
               ["Vagrant state", "infra/.vagrant/ is committed, including the VM's SSH private key", "Remove it from Git and ignore .vagrant/ (see below)"],
               ["Local secrets", "Dashboard and Setup files in ~/.config/devops-dashboard with mode 600", "Optionally move to the desktop keyring"],
               ["Network exposure", "All services on a host-only network, not reachable from outside the computer", "Add TLS and an ingress before exposing anything"],
               ["Passwords", "Generated per installation by DevOps Setup", "Use a password manager; never reuse passwords"]],
              [32 * mm, 74 * mm, 64 * mm]),
          Spacer(1, 6),
          P("To stop tracking Vagrant's local state (it is specific to each computer and contains the VM's key):"),
          code_block("echo '.vagrant/' >> .gitignore\ngit rm -r --cached infra/.vagrant\n"
                     "git commit -m \"Stop tracking Vagrant state\" && git push"),
          P("The key only opens the VM on its host-only network, but it remains in the repository's history; recreating the VM "
            "(vagrant destroy, then vagrant up) generates a new one."),
          CondPageBreak(60 * mm), P("13. Possible improvements", h1)]
    s += B(["Instant builds with a GitHub webhook through a tunnel (for example smee.io) instead of polling.",
            "A frontend that lists and creates items through the API, so the demo is visible in the page itself.",
            "Frontend analysis in SonarQube and test coverage reports with JaCoCo.",
            "Image vulnerability scanning (for example Trivy) as a pipeline stage before the push.",
            "A Helm chart for the application instead of sed-based placeholders.",
            "An Ingress with TLS instead of port-forwards, and Alertmanager rules for failures."])

    # ------------------------------------------------------------------ appendices
    s += [PageBreak(), P("Appendix A. Jenkinsfile", h1), file_excerpt("Jenkinsfile"),
          PageBreak(), P("Appendix B. infra/provision.sh", h1), file_excerpt("infra/provision.sh"),
          PageBreak(), P("Appendix C. Kubernetes manifests", h1),
          P("k8s/mysql.yaml", h2), file_excerpt("k8s/mysql.yaml"),
          P("k8s/frontend.yaml", h2), file_excerpt("k8s/frontend.yaml"),
          P("k8s/backend.yaml (Service and HorizontalPodAutoscaler)", h2), file_excerpt("k8s/backend.yaml", 39)]
    return s


if __name__ == "__main__":
    doc = Doc(OUT)
    doc.multiBuild(build())
    print("wrote", OUT)
