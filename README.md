# DevOps App — CI/CD pipeline with Jenkins, SonarQube, Docker Hub and Kubernetes

A complete DevOps workflow for a **Spring Boot** backend and an **Angular** frontend backed by **MySQL**.
Every push to GitHub is built with **Maven**, analysed by **SonarQube**, packaged as **Docker** images pushed to **Docker Hub**, deployed to **Kubernetes (Minikube)**, and monitored with **Prometheus + Grafana**. The whole environment runs in an **Ubuntu** VM created by **Vagrant**.

## Architecture

```mermaid
flowchart LR
    dev([Developer]) -->|git push| gh[GitHub]

    subgraph host[Ultramarine host · KVM/libvirt + Vagrant]
      subgraph vm[Ubuntu 24.04 VM · 192.168.56.10]
        jenkins[Jenkins<br/>Maven · Docker build]
        sonar[SonarQube]
        subgraph mk[Minikube · Kubernetes]
          subgraph ns1[namespace devops]
            fe[Angular + nginx ×2] --> be[Spring Boot ×2–4]
            be --> db[(MySQL)]
          end
          subgraph ns2[namespace monitoring]
            prom[Prometheus] --> graf[Grafana]
          end
        end
      end
    end

    gh -->|poll every 2 min| jenkins
    jenkins -->|code analysis| sonar
    jenkins -->|push images| hub[Docker Hub]
    hub -->|pull images| mk
    jenkins -->|kubectl apply| mk
    be -. /actuator/prometheus .-> prom
```

## Tech stack

| Area | Tool |
| --- | --- |
| Virtual environment | Vagrant + libvirt/KVM, Ubuntu 24.04 |
| Build | Maven, JDK 21 |
| CI/CD | Jenkins (declarative pipeline) |
| Code quality | SonarQube Community Build |
| Images / registry | Docker, Docker Hub |
| Orchestration | Kubernetes on Minikube |
| Backend | Spring Boot 3 (Web, Data JPA, Actuator, Micrometer) |
| Frontend | Angular, served by nginx |
| Database | MySQL 8.4 |
| Monitoring | Prometheus + Grafana (kube-prometheus-stack) |

## Repository structure

```text
devops-app/
├── backend/              Spring Boot API (Maven) + Dockerfile
├── frontend/             Angular app + nginx.conf + Dockerfile
├── k8s/                  Kubernetes manifests
│   ├── namespace.yaml
│   ├── mysql.yaml        Secret, PVC, Deployment, Service
│   ├── backend.yaml      Deployment, Service, HorizontalPodAutoscaler
│   ├── frontend.yaml     Deployment, NodePort Service (30080)
│   └── servicemonitor.yaml
├── infra/                Vagrantfile + provision.sh (the VM)
└── Jenkinsfile           CI/CD pipeline
```

## CI/CD pipeline

Jenkins polls GitHub every ~2 minutes and runs these stages on each new commit:

1. **Checkout** — pull the code from GitHub
2. **Build & test backend** — `mvn clean verify` (tests run against H2, no MySQL needed)
3. **SonarQube analysis** — static analysis of the backend
4. **Quality Gate** — the pipeline stops if the code fails SonarQube's rules
5. **Build Docker images** — backend and frontend, tagged with the build number and `latest`
6. **Push to Docker Hub** — `malek321/devops-backend`, `malek321/devops-frontend`
7. **Deploy to Kubernetes** — `kubectl apply` of `k8s/` with the new image tag, then waits for the rollout

## API

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/items` | List all items |
| POST | `/api/items` | Create an item, body `{"name": "..."}` |
| GET | `/actuator/health` | Health (used by Kubernetes probes) |
| GET | `/actuator/prometheus` | Metrics scraped by Prometheus |

The frontend's nginx forwards `/api/*` to the backend Service, so the browser only talks to one origin.

## Getting started

### Prerequisites (host)

- Linux with KVM (tested on Ultramarine Linux / Fedora), 16 GB RAM or more, ~80 GB free disk
- `vagrant`, `vagrant-libvirt`, libvirt, git
- A Docker Hub account and a GitHub account

```bash
sudo dnf install -y @virtualization vagrant vagrant-libvirt git
sudo systemctl enable --now libvirtd
sudo usermod -aG libvirt $USER   # then log out and back in
```

### 1. Create the VM

```bash
git clone https://github.com/Malek720/devops-app.git
cd devops-app/infra
vagrant up --provider=libvirt     # installs JDK, Maven, Docker, Jenkins, kubectl, Minikube, Helm
vagrant ssh
```

### 2. Inside the VM: cluster, SonarQube, monitoring

```bash
# Kubernetes
minikube start --driver=docker --cpus=4 --memory=6g --disk-size=40g
minikube addons enable metrics-server

# Give Jenkins access to the cluster
kubectl config view --flatten --minify > /tmp/kubeconfig
sudo mkdir -p /var/lib/jenkins/.kube
sudo cp /tmp/kubeconfig /var/lib/jenkins/.kube/config
sudo chown -R jenkins:jenkins /var/lib/jenkins/.kube && rm /tmp/kubeconfig

# SonarQube
docker run -d --name sonarqube --restart unless-stopped -p 9000:9000 \
  -v sonarqube_data:/opt/sonarqube/data \
  -v sonarqube_extensions:/opt/sonarqube/extensions \
  -v sonarqube_logs:/opt/sonarqube/logs \
  sonarqube:community

# Prometheus + Grafana
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm install monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false \
  --set alertmanager.enabled=false \
  --set grafana.adminPassword='<choose-a-password>'
```

### 3. Configure SonarQube and Jenkins

- **SonarQube** (`:9000`): change the admin password, generate a *Global Analysis Token*, allow `192.168.56.10` under *Security → Allowed addresses*, and add a webhook to `http://192.168.56.10:8080/sonarqube-webhook/`.
- **Jenkins** (`:8080`): install the *SonarQube Scanner* plugin, then add:
  - credential `dockerhub-creds` (username + Docker Hub access token, Read & Write)
  - credential `sonar-token` (secret text)
  - SonarQube server named `sonarqube` at `http://localhost:9000`
- Create a **Pipeline** job using *Pipeline script from SCM* → this repo, branch `*/main`, script path `Jenkinsfile`, then **Build Now**.

### 4. Open the services

Run the port-forward helper inside the VM (see `infra/` or create `~/forward.sh`), then browse from the host:

| Service | URL |
| --- | --- |
| Application | http://192.168.56.10:8081 |
| Jenkins | http://192.168.56.10:8080 |
| SonarQube | http://192.168.56.10:9000 |
| Grafana | http://192.168.56.10:3000 |
| Prometheus | http://192.168.56.10:9090 |

In Grafana, import dashboard **4701** (JVM Micrometer) and select `application = backend`.

## Daily use

```bash
# start
cd infra && vagrant up && vagrant ssh
minikube start --driver=docker --cpus=4 --memory=6g --disk-size=40g
~/forward.sh

# stop
minikube stop && exit
vagrant halt
```

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `Network ... is not available` on `vagrant up` | Keep `lv.qemu_use_session = false` in the Vagrantfile |
| Jenkins can't reach Docker | `sudo usermod -aG docker jenkins && sudo systemctl restart jenkins` |
| Jenkins `kubectl` fails | `minikube start`, then copy the kubeconfig again (step 2) |
| Quality Gate times out | Check the SonarQube webhook and *Allowed addresses* |
| Deploy times out on first run | MySQL image pull + init is slow; rerun the build |
| Grafana panels show red ⚠ | Add a dashboard variable `DS_PROMETHEUS` of type *Data source → Prometheus* |
| Pages on :8081/:3000/:9090 stop loading | Run `~/forward.sh` again |

## Author

Malek Ben Sassi + Amin Ben Hassin

## Documentation

![Architecture](docs/architecture.svg)

- [Demo script](docs/DEMO.md): 12-minute live walkthrough of the pipeline
- [Technical documentation (PDF)](docs/DevOps-Project-Documentation.pdf): architecture, code and operation of the whole project
